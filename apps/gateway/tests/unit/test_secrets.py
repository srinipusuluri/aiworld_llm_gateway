"""UC55: secret references (env/file/vault/awssm), TTL cache, rotation, redaction."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from gateway.config import ConfigError, Settings
from gateway.secrets import (
    SecretError,
    SecretResolver,
    SecretsConfig,
    get_resolver,
    install_log_redaction,
    is_ref,
    mask_ref,
)

SECRET = "s3cr3t-value-123456"


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


def make(handler=None, **cfg):
    clock = Clock()
    transport = httpx.MockTransport(handler) if handler else None
    r = SecretResolver(SecretsConfig(**cfg), transport=transport, clock=clock)
    return r, clock


def test_is_ref_and_literals():
    assert is_ref("env:X") and is_ref("vault:a/b#k") and is_ref("awssm:id#k")
    assert not is_ref("plain-value") and not is_ref("http://x") and not is_ref(None)
    r, _ = make()
    assert r.resolve("literal:thing") == "literal:thing"


def test_env(monkeypatch):
    monkeypatch.setenv("UC55_KEY", SECRET)
    r, _ = make()
    assert r.resolve("env:UC55_KEY") == SECRET
    with pytest.raises(SecretError) as e:
        r.resolve("env:UC55_MISSING")
    assert e.value.code == "not_found"


def test_file_and_allowlist(tmp_path):
    f = tmp_path / "token"
    f.write_text(SECRET + "\n")
    r, _ = make()
    assert r.resolve(f"file:{f}") == SECRET
    r2, _ = make(file_allowed_dirs=("/nonexistent-dir",))
    with pytest.raises(SecretError) as e:
        r2.resolve(f"file:{f}")
    assert e.value.code == "file_not_allowed"
    with pytest.raises(SecretError):
        r.resolve("file:relative/path")


def test_vault_kv2():
    seen = {}

    def h(req: httpx.Request):
        seen["url"], seen["tok"] = str(req.url), req.headers.get("x-vault-token")
        return httpx.Response(200, json={"data": {"data": {"api_key": SECRET, "other": "z"}}})

    r, _ = make(h, vault_addr="https://vault.example:8200", vault_token="root-tok")
    assert r.resolve("vault:team/openai#api_key") == SECRET
    assert seen["url"] == "https://vault.example:8200/v1/secret/data/team/openai"
    assert seen["tok"] == "root-tok"
    with pytest.raises(SecretError) as e:
        r.resolve("vault:team/openai#missing")
    assert e.value.code == "not_found"


def test_vault_errors_and_unconfigured():
    r, _ = make(lambda req: httpx.Response(403, text="denied: token=abc"),
                vault_addr="https://v", vault_token="t")
    with pytest.raises(SecretError) as e:
        r.resolve("vault:p#k")
    assert e.value.code == "access_denied" and "abc" not in str(e.value)
    r2, _ = make()
    with pytest.raises(SecretError) as e:
        r2.resolve("vault:p#k")
    assert e.value.code == "backend_not_configured"


def test_vault_token_can_be_a_ref(monkeypatch):
    monkeypatch.setenv("UC55_VTOK", "tok-from-env")
    seen = {}

    def h(req):
        seen["tok"] = req.headers["x-vault-token"]
        return httpx.Response(200, json={"data": {"data": {"k": SECRET}}})

    r, _ = make(h, vault_addr="https://v", vault_token="env:UC55_VTOK")
    assert r.resolve("vault:p#k") == SECRET and seen["tok"] == "tok-from-env"


def test_awssm_signed_request_and_json_key():
    seen = {}

    def h(req: httpx.Request):
        seen["auth"] = req.headers["authorization"]
        seen["target"] = req.headers["x-amz-target"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"SecretString": json.dumps({"key": SECRET})})

    r, _ = make(h, aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="sk/EXAMPLEKEY",
                aws_region="eu-west-1")
    assert r.resolve("awssm:prod/openai#key") == SECRET
    assert seen["target"] == "secretsmanager.GetSecretValue"
    assert seen["body"] == {"SecretId": "prod/openai"}
    assert seen["auth"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/eu-west-1/secretsmanager/aws4_request" in seen["auth"]
    assert "sk/EXAMPLEKEY" not in seen["auth"]


def test_awssm_plain_string_and_not_found():
    r, _ = make(lambda q: httpx.Response(200, json={"SecretString": SECRET}),
                aws_access_key_id="A", aws_secret_access_key="B")
    assert r.resolve("awssm:plain") == SECRET
    r2, _ = make(lambda q: httpx.Response(400, json={"__type": "ResourceNotFoundException"}),
                 aws_access_key_id="A", aws_secret_access_key="B")
    with pytest.raises(SecretError) as e:
        r2.resolve("awssm:nope")
    assert e.value.code == "not_found"


def test_ttl_cache_and_rotation(monkeypatch):
    monkeypatch.setenv("UC55_ROT", "v1-secret-aaaa")
    r, clock = make(ttl_s=60)
    assert r.resolve("env:UC55_ROT") == "v1-secret-aaaa"
    monkeypatch.setenv("UC55_ROT", "v2-secret-bbbb")
    assert r.resolve("env:UC55_ROT") == "v1-secret-aaaa"  # cached
    clock.t = 61
    assert r.resolve("env:UC55_ROT") == "v2-secret-bbbb"  # TTL expiry
    monkeypatch.setenv("UC55_ROT", "v3-secret-cccc")
    assert r.invalidate("env:UC55_ROT") == 1  # explicit rotation
    assert r.resolve("env:UC55_ROT") == "v3-secret-cccc"
    assert r.version("env:UC55_ROT") == 3


def test_stale_served_when_backend_fails(monkeypatch):
    monkeypatch.setenv("UC55_ST", "stale-secret-1")
    r, clock = make(ttl_s=10)
    r.resolve("env:UC55_ST")
    monkeypatch.delenv("UC55_ST")
    clock.t = 11
    assert r.resolve("env:UC55_ST") == "stale-secret-1"
    assert r.stats["stale_served"] == 1
    clock.t = 10 * 5 + 1  # past grace
    with pytest.raises(SecretError):
        r.resolve("env:UC55_ST")


def test_test_method_never_returns_value(monkeypatch):
    monkeypatch.setenv("UC55_T", SECRET)
    r, _ = make()
    assert r.test("env:UC55_T") == (True, None)
    assert r.test("env:UC55_NOPE") == (False, "not_found")


def test_mask_ref_hides_locator():
    assert SECRET not in mask_ref("env:UC55_T")
    m = mask_ref("vault:team/openai#api_key")
    assert "openai" not in m and "api_key" not in m and m.startswith("vault:")
    assert "/etc/secrets/db" not in mask_ref("file:/etc/secrets/db")


def test_redact_and_log_filter(monkeypatch, caplog):
    monkeypatch.setenv("UC55_LOG", SECRET)
    r, _ = make()
    from gateway.secrets import set_resolver
    set_resolver(r)
    install_log_redaction()
    r.resolve("env:UC55_LOG")
    assert SECRET not in r.redact(f"token={SECRET}")
    with caplog.at_level(logging.INFO, logger="gateway.test"):
        logging.getLogger("gateway.test").info("using key %s now", SECRET)
    assert SECRET not in caplog.text and "[REDACTED]" in caplog.text


def _settings(**kw):
    return Settings(_env_file=None, ENVIRONMENT="test", DATABASE_URL="sqlite+aiosqlite://", **kw)


def test_settings_resolves_startup_refs_and_keeps_provider_refs_lazy(monkeypatch):
    monkeypatch.setenv("UC55_PEPPER", "pepper-from-env-value")
    monkeypatch.setenv("UC55_OAI", "sk-platform-key-1234")
    s = _settings(API_KEY_PEPPER="env:UC55_PEPPER", OPENAI_API_KEY="env:UC55_OAI")
    assert s.api_key_pepper == "pepper-from-env-value"
    assert s.effective_pepper == "pepper-from-env-value"
    assert s.openai_api_key == "env:UC55_OAI"  # lazy
    assert s.secret_refs == {"api_key_pepper": "env:UC55_PEPPER",
                             "openai_api_key": "env:UC55_OAI"}
    assert s.resolve_secret(s.openai_api_key) == "sk-platform-key-1234"
    assert get_resolver().redact("x sk-platform-key-1234") == "x [REDACTED]"


def test_settings_unresolvable_ref_fails_without_leak():
    with pytest.raises(ConfigError) as e:
        _settings(JWT_SECRET="env:UC55_DEFINITELY_MISSING")
    assert "jwt_secret" in str(e.value) and "not_found" in str(e.value)


def test_database_url_and_jwt_from_file(tmp_path):
    f = tmp_path / "db"
    f.write_text("sqlite+aiosqlite:///./from-file.db\n")
    s = Settings(_env_file=None, ENVIRONMENT="test", DATABASE_URL=f"file:{f}")
    assert s.effective_database_url == "sqlite+aiosqlite:///./from-file.db"
