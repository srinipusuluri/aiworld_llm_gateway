import pytest
from pydantic import ValidationError

from gateway.config import ConfigError, Settings, resolve_database_url
from gateway.contracts.chat import ChatCompletionRequest
from gateway.contracts.errors import GatewayError
from gateway.core.ids import completion_id, ulid
from gateway.storage.kv import MemoryKV

MSG = [{"role": "user", "content": "hi"}]


def req(**kw):
    return ChatCompletionRequest(model="m", messages=MSG, **kw)


def test_temperature_bounds():
    req(temperature=0)
    req(temperature=2)
    for bad in (-0.1, 2.1):
        with pytest.raises(ValidationError):
            req(temperature=bad)


def test_max_tokens_positive():
    req(max_tokens=1)
    with pytest.raises(ValidationError):
        req(max_tokens=0)
    with pytest.raises(ValidationError):
        req(max_completion_tokens=-5)


def test_messages_min_one_and_extra_ignored():
    with pytest.raises(ValidationError):
        ChatCompletionRequest(model="m", messages=[])
    r = req(unknown_field=123, logit_bias={})
    assert not hasattr(r, "unknown_field")


def test_error_envelope_shape():
    env = GatewayError("rate_limit_exceeded", "slow down").envelope("req_1")
    assert env == {
        "error": {
            "message": "slow down", "type": "rate_limit_error",
            "code": "rate_limit_exceeded", "param": None, "request_id": "req_1",
        }
    }
    assert GatewayError("model_not_found").status == 404


def test_ids():
    assert len(ulid()) == 26
    assert completion_id().startswith("chatcmpl-gw-")
    assert ulid() != ulid()


async def test_memory_kv_semantics():
    now = [1000.0]
    kv = MemoryKV(clock=lambda: now[0])
    assert await kv.get("a") is None
    await kv.set("a", "1", ttl_s=10)
    assert await kv.get("a") == "1"
    now[0] += 11
    assert await kv.get("a") is None
    assert await kv.set_nx("lock", "x", ttl_s=5) is True
    assert await kv.set_nx("lock", "y", ttl_s=5) is False
    now[0] += 6
    assert await kv.set_nx("lock", "y", ttl_s=5) is True
    assert await kv.incr("c", ttl_s=10) == 1
    now[0] += 5
    assert await kv.incr("c", 4, ttl_s=10) == 5  # ttl only on create
    now[0] += 6
    assert await kv.get("c") is None
    assert await kv.incr("c", 2) == 2
    await kv.delete("c")
    assert await kv.get("c") is None
    assert await kv.ping()


def test_prod_settings_refuse_missing_secrets():
    with pytest.raises(ConfigError):
        Settings(_env_file=None, ENVIRONMENT="production")
    s = Settings(_env_file=None, ENVIRONMENT="production", API_KEY_PEPPER="p",
                 JWT_SECRET="j" * 32)
    assert s.is_production
    assert s.effective_pepper == "p" and s.effective_jwt_secret == "j" * 32


def test_prod_rejects_short_or_placeholder_secrets():
    with pytest.raises(ConfigError, match="32 bytes"):
        Settings(_env_file=None, ENVIRONMENT="production", API_KEY_PEPPER="p", JWT_SECRET="j" * 31)
    with pytest.raises(ConfigError):
        Settings(_env_file=None, ENVIRONMENT="prod", API_KEY_PEPPER="change-me-pepper",
                 JWT_SECRET="j" * 40)
    with pytest.raises(ConfigError):
        Settings(_env_file=None, ENVIRONMENT="prod", API_KEY_PEPPER="ok",
                 JWT_SECRET="change-me-jwt-secret-at-least-32-bytes")


def test_vercel_env_production_and_vercel_requires_secrets(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    assert Settings(_env_file=None, API_KEY_PEPPER="p", JWT_SECRET="j" * 32).is_production
    with pytest.raises(ConfigError):
        Settings(_env_file=None)
    monkeypatch.delenv("VERCEL_ENV")
    monkeypatch.setenv("VERCEL", "1")  # preview deployment: still refuses missing secrets
    with pytest.raises(ConfigError):
        Settings(_env_file=None, ENVIRONMENT="development")


def test_dev_secret_fallbacks_only_outside_prod_and_vercel(monkeypatch):
    from gateway.config import DEV_JWT_SECRET, DEV_PEPPER
    s = Settings(_env_file=None, ENVIRONMENT="development")
    assert s.effective_pepper == DEV_PEPPER and s.effective_jwt_secret == DEV_JWT_SECRET


def test_empty_env_values_ignored(monkeypatch):
    monkeypatch.setenv("AUTO_MIGRATE", "")
    monkeypatch.setenv("DATABASE_URL", "")
    s = Settings(_env_file=None)
    assert s.auto_migrate is True and s.database_url is None


def test_effective_mock_fallback():
    assert Settings(_env_file=None).effective_mock_fallback is True
    assert Settings(_env_file=None, OPENAI_API_KEY="sk-x").effective_mock_fallback is False
    assert Settings(_env_file=None, OPENAI_API_KEY="sk-x",
                    MOCK_FALLBACK="true").effective_mock_fallback is True


def test_kv_aliases_and_vercel_fallback(monkeypatch):
    s = Settings(_env_file=None, KV_REST_API_URL="https://x", KV_REST_API_TOKEN="t")
    assert s.kv_backend == "upstash"
    monkeypatch.setenv("VERCEL", "1")
    s = Settings(_env_file=None, API_KEY_PEPPER="pp", JWT_SECRET="j" * 40)
    assert s.ephemeral_storage
    assert resolve_database_url(s) == "sqlite+aiosqlite:////tmp/gateway.db"


async def test_health_and_error_envelope(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert (await client.get("/version")).status_code == 200
    assert (await client.get("/ready")).json() == {"status": "ok"}
    r = await client.get("/api/index/health")
    assert r.status_code == 200
