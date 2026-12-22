"""Idempotent seed (plan C5): models, routes, demo tenants/apps/key, admin, policies."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from functools import lru_cache

import anyio.to_thread

from ..config import Settings
from ..contracts.admin import ApiKeyRecord
from ..contracts.policy import GuardrailPolicy, ModelPolicy
from ..contracts.registry import (
    Application,
    ModelCapabilities,
    ModelConfig,
    RouteAlias,
    Tenant,
)
from ..core.ids import new_id

DEMO_KEY_ID = "key_demo"
PLATFORM_TENANT_ID = "platform"  # system tenant owning the platform_admin identity
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


# ---- local helpers (auth module owns the canonical versions; formats are identical) ----
def hash_api_key(raw: str, pepper: str | None) -> str:
    return hmac.new((pepper or "").encode(), raw.encode(), hashlib.sha256).hexdigest()


def generate_api_key() -> str:
    return "sk-gw-" + secrets.token_urlsafe(32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                        maxmem=64 * 1024 * 1024)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r),
                              p=int(p), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(calc, bytes.fromhex(dk))
    except Exception:  # noqa: BLE001
        return False


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """Computed once (first use); unknown usernames are verified against it."""
    return hash_password("dummy-password-for-timing")


def _verify_blocking(password: str, stored: str | None) -> bool:
    # Exactly one scrypt verification on every path, known user or not.
    ok = check_password(password, stored if stored is not None else _dummy_hash())
    return ok and stored is not None


async def verify_admin_password(store, username: str, password: str) -> bool:
    """True if `username` is a bootstrapped platform admin and the password matches.
    scrypt runs in a worker thread so it never blocks the event loop."""
    stored = await store.admin_users.get_hash(username)
    return await anyio.to_thread.run_sync(_verify_blocking, password, stored)


# ---- seed data ----
def _m(alias, provider, model_id, ctx, inp, out, *, tools=True, vision=False, json_mode=True,
       fallbacks=(), tags=("external",), max_out=4096, desc=None) -> ModelConfig:
    return ModelConfig(
        alias=alias, provider=provider, model_id=model_id, context_window=ctx,
        max_output_tokens=max_out,
        capabilities=ModelCapabilities(text=True, vision=vision, tools=tools,
                                       streaming=True, json_mode=json_mode),
        input_cost_per_1k=inp, output_cost_per_1k=out, fallbacks=list(fallbacks),
        tags=list(tags), description=desc)


SEED_MODELS = [
    _m("gpt-4o", "openai", "gpt-4o", 128000, 0.0025, 0.01, vision=True, fallbacks=["sonnet"],
       max_out=16384, desc="OpenAI flagship multimodal"),
    _m("gpt-4o-mini", "openai", "gpt-4o-mini", 128000, 0.00015, 0.0006, vision=True,
       fallbacks=["haiku"], max_out=16384, desc="OpenAI small, fast"),
    _m("sonnet", "anthropic", "claude-sonnet-4-5", 200000, 0.003, 0.015, vision=True,
       fallbacks=["gpt-4o"], max_out=8192, desc="Anthropic balanced"),
    _m("haiku", "anthropic", "claude-haiku-4-5", 200000, 0.001, 0.005, vision=True,
       fallbacks=["gpt-4o-mini"], max_out=8192, desc="Anthropic fast"),
    _m("gemini-flash", "gemini", "gemini-2.0-flash", 1000000, 0.0001, 0.0004, vision=True,
       max_out=8192, desc="Google fast multimodal"),
    _m("mistral-small", "mistral", "mistral-small-latest", 32000, 0.0002, 0.0006,
       desc="Mistral small"),
    _m("llama-70b", "groq", "llama-3.3-70b-versatile", 128000, 0.00059, 0.00079,
       desc="Llama 3.3 70B on Groq"),
    _m("llama-local", "ollama", "llama3.1", 128000, 0.0, 0.0, json_mode=False,
       tags=("private",), desc="Self-hosted Llama (private)"),
    _m("mock-echo", "mock", "mock-echo", 128000, 0.0, 0.0, tags=("private",),
       desc="Mock provider: echoes the (redacted) prompt"),
    _m("mock-fail", "mock", "mock-fail", 128000, 0.0, 0.0, tags=("private",),
       desc="Mock provider: always fails (fallback demo)"),
]

SEED_ROUTES = [
    RouteAlias(alias="fast", targets=["gemini-flash", "gpt-4o-mini", "haiku", "mock-echo"],
               description="Lowest latency"),
    RouteAlias(alias="reasoning", targets=["sonnet", "gpt-4o", "mock-echo"],
               description="Best reasoning"),
    RouteAlias(alias="economical", strategy="cheapest",
               targets=["llama-70b", "gemini-flash", "gpt-4o-mini", "mistral-small", "mock-echo"],
               description="Cheapest first"),
    RouteAlias(alias="premium", targets=["gpt-4o", "sonnet"], description="Top quality"),
    RouteAlias(alias="private", targets=["llama-local", "mock-echo"],
               description="Private models only"),
    RouteAlias(alias="multimodal", targets=["gpt-4o", "gemini-flash", "sonnet"],
               description="Vision capable"),
    RouteAlias(alias="demo-fallback", targets=["mock-fail", "mock-echo"],
               description="Shows fallback: first fails, second answers"),
]


async def seed(store, settings: Settings) -> dict[str, int]:
    """Insert missing seed rows; never overwrites existing (operator-edited) rows."""
    now = datetime.now(UTC)
    created = {"models": 0, "routes": 0, "tenants": 0, "applications": 0, "policies": 0,
               "guardrails": 0, "api_keys": 0, "admin": 0}

    for m in SEED_MODELS:
        if await store.models.get(m.alias) is None:
            await store.models.upsert(m)
            created["models"] += 1
    for r in SEED_ROUTES:
        if await store.routes.get(r.alias) is None:
            await store.routes.upsert(r)
            created["routes"] += 1

    for tid, name in ((PLATFORM_TENANT_ID, "Platform"), ("acme", "Company A"),
                      ("globex", "Globex Corporation")):
        if await store.tenants.get(tid) is None:
            await store.tenants.create(Tenant(id=tid, name=name, created_at=now))
            created["tenants"] += 1
        if await store.guardrails.get(tid) is None:
            await store.guardrails.put(GuardrailPolicy(tenant_id=tid))
            created["guardrails"] += 1

    apps = [
        Application(id="salesforce-crm", tenant_id="acme", name="Salesforce CRM",
                    allowed_models=["fast", "economical", "sonnet", "mock-echo",
                                    "demo-fallback"], locked_models=True, created_at=now),
        Application(id="support-bot", tenant_id="globex", name="Support Bot",
                    allowed_models=["*"], created_at=now),
    ]
    for a in apps:
        if await store.applications.get(a.id, a.tenant_id) is None:
            await store.applications.create(a)
            created["applications"] += 1

    policies = [
        ModelPolicy(id="pol_acme_crm_budget", tenant_id="acme", application_id="salesforce-crm",
                    model_alias="*", allowed=True, daily_token_budget=200_000, rpm_limit=60,
                    locked=True),
        ModelPolicy(id="pol_acme_no_premium", tenant_id="acme", application_id=None,
                    model_alias="premium", allowed=False, locked=True),
        ModelPolicy(id="pol_globex_default", tenant_id="globex", application_id=None,
                    model_alias="*", allowed=True, max_tokens=2048, rpm_limit=120),
    ]
    for p in policies:
        if await store.policies.get(p.id, p.tenant_id) is None:
            await store.policies.create(p)
            created["policies"] += 1

    if settings.demo_api_key:
        h = hash_api_key(settings.demo_api_key, settings.effective_pepper)
        existing = await store.api_keys.get(DEMO_KEY_ID, "acme")
        if existing is None:
            await store.api_keys.create(ApiKeyRecord(
                id=DEMO_KEY_ID, name="Demo key", tenant_id="acme",
                application_id="salesforce-crm", key_prefix=settings.demo_api_key[:12],
                roles=["app"], status="active", created_at=now, key_hash=h,
                created_by="seed"))
            created["api_keys"] += 1
        elif existing.key_hash != h:  # pepper or DEMO_API_KEY changed
            await store.api_keys.set_hash(DEMO_KEY_ID, "acme", h, settings.demo_api_key[:12])

    if settings.admin_username and settings.admin_password:
        stored = await store.admin_users.get_hash(settings.admin_username)
        if stored is None or not check_password(settings.admin_password, stored):
            await store.admin_users.put(settings.admin_username,
                                        hash_password(settings.admin_password))
            created["admin"] += 1

    # Optional feature seeds: gateway/storage/seed_<name>.py exposing
    # `async def seed_<name>(store, settings) -> dict[str, int]`. Missing modules are skipped.
    import importlib

    for feature in ("rag", "tools", "embeddings", "extras", "limits", "evals",
                    "governance", "byok", "config_mgmt", "analytics"):
        try:
            mod = importlib.import_module(f"gateway.storage.seed_{feature}")
        except ModuleNotFoundError as exc:
            if exc.name != f"gateway.storage.seed_{feature}":
                raise
            continue
        for key, n in (await getattr(mod, f"seed_{feature}")(store, settings)).items():
            created[key] = created.get(key, 0) + n
    return created


async def create_api_key(store, settings: Settings, *, tenant_id: str, application_id: str | None,
                         name: str, roles: list[str] | None = None,
                         expires_in_days: int | None = None) -> tuple[ApiKeyRecord, str]:
    from datetime import timedelta
    raw = generate_api_key()
    now = datetime.now(UTC)
    rec = ApiKeyRecord(
        id=new_id("key"), name=name, tenant_id=tenant_id, application_id=application_id,
        key_prefix=raw[:12], roles=roles or ["app"], status="active", created_at=now,
        expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
        key_hash=hash_api_key(raw, settings.effective_pepper), created_by="cli")
    await store.api_keys.create(rec)
    return rec, raw
