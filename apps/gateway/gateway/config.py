"""Gateway settings (pydantic-settings)."""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EPHEMERAL_SQLITE_URL = "sqlite+aiosqlite:////tmp/gateway.db"

# Environments where fixed dev secrets are tolerated. Anything else (production, staging,
# prd, ...) and anything on Vercel requires real secrets.
DEV_ENVIRONMENTS = frozenset({"development", "local", "test"})
# Fixed dev-only secrets: used ONLY when ENVIRONMENT is a dev env and not on Vercel.
DEV_PEPPER = "dev-only-api-key-pepper"
DEV_JWT_SECRET = "dev-only-jwt-secret-0123456789abcdef0123456789"
MIN_JWT_SECRET_BYTES = 32
_PLACEHOLDER_MARKERS = ("change-me", "changeme", "replace-me", "replace_me", "your-secret",
                        "your_secret", "<", "xxxx")


def _is_placeholder(value: str) -> bool:
    v = value.strip().lower()
    return not v or any(m in v for m in _PLACEHOLDER_MARKERS)


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", populate_by_name=True, env_ignore_empty=True
    )

    environment: str = Field("development", validation_alias="ENVIRONMENT")
    log_level: str = Field("INFO", validation_alias="LOG_LEVEL")
    database_url: str | None = Field(None, validation_alias="DATABASE_URL")
    auto_migrate: bool = Field(True, validation_alias="AUTO_MIGRATE")
    # G6 high availability / DR
    database_replica_url: str | None = Field(None, validation_alias="DATABASE_REPLICA_URL")
    replica_retry_s: float = Field(15.0, validation_alias="REPLICA_RETRY_S", ge=0)
    kv_fallback_memory: bool = Field(True, validation_alias="KV_FALLBACK_MEMORY")
    kv_retry_s: float = Field(10.0, validation_alias="KV_RETRY_S", ge=0)
    ready_check_timeout_s: float = Field(2.0, validation_alias="READY_CHECK_TIMEOUT_S", gt=0)
    backup_dir: str | None = Field(None, validation_alias="BACKUP_DIR")
    # None = auto: on for local/dev, off in production (see effective_seed_demo_data).
    seed_demo_data: bool | None = Field(None, validation_alias="SEED_DEMO_DATA")
    enable_docs: bool | None = Field(None, validation_alias="ENABLE_DOCS")
    max_body_bytes: int = Field(4_194_304, validation_alias="MAX_BODY_BYTES", ge=1)
    auth_rate_limit_per_min: int = Field(10, validation_alias="AUTH_RATE_LIMIT_PER_MIN", ge=1)

    upstash_url: str | None = Field(
        None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_URL", "KV_REST_API_URL")
    )
    upstash_token: str | None = Field(
        None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_TOKEN")
    )

    api_key_pepper: str | None = Field(None, validation_alias="API_KEY_PEPPER")
    # Number of trusted reverse proxies in front of the app (X-Forwarded-For is only honoured
    # when > 0; the client IP is the Nth entry from the RIGHT). Default: 1 on Vercel, else 0.
    trusted_proxy_hops: int | None = Field(None, ge=0, validation_alias="TRUSTED_PROXY_HOPS")
    # Lowest audit-log retention (days) a tenant_admin may set; platform_admin may go lower
    # (never below the hard floor of 30).
    governance_audit_floor_days: int = Field(30, validation_alias="GOVERNANCE_AUDIT_FLOOR_DAYS")
    # Shared secret guarding /cron/purge (Vercel cron sends it as a Bearer token).
    cron_secret: str | None = Field(None, validation_alias="CRON_SECRET")
    demo_api_key: str | None = Field(None, validation_alias="DEMO_API_KEY")
    jwt_secret: str | None = Field(None, validation_alias="JWT_SECRET")
    jwt_issuer: str = Field("llm-gateway", validation_alias="JWT_ISSUER")
    jwt_audience: str = Field("llm-gateway", validation_alias="JWT_AUDIENCE")
    jwt_ttl_minutes: int = Field(60, validation_alias="JWT_TTL_MINUTES")

    oidc_issuer: str | None = Field(None, validation_alias="OIDC_ISSUER")
    oidc_audience: str | None = Field(None, validation_alias="OIDC_AUDIENCE")
    oidc_jwks_url: str | None = Field(None, validation_alias="OIDC_JWKS_URL")
    oidc_tenant_claim: str = Field("tenant_id", validation_alias="OIDC_TENANT_CLAIM")
    oidc_roles_claim: str = Field("roles", validation_alias="OIDC_ROLES_CLAIM")
    # Roles an IdP token may confer. platform_admin is never granted unless listed here.
    oidc_allowed_roles: str = Field("tenant_admin,developer,app,viewer",
                                    validation_alias="OIDC_ALLOWED_ROLES")

    admin_username: str | None = Field(None, validation_alias="ADMIN_USERNAME")
    admin_password: str | None = Field(None, validation_alias="ADMIN_PASSWORD")
    cors_allowed_origins: str = Field("", validation_alias="CORS_ALLOWED_ORIGINS")

    openai_api_key: str | None = Field(None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str = Field("https://api.openai.com/v1", validation_alias="OPENAI_BASE_URL")
    anthropic_api_key: str | None = Field(None, validation_alias="ANTHROPIC_API_KEY")
    gemini_api_key: str | None = Field(None, validation_alias="GEMINI_API_KEY")
    mistral_api_key: str | None = Field(None, validation_alias="MISTRAL_API_KEY")
    groq_api_key: str | None = Field(None, validation_alias="GROQ_API_KEY")
    together_api_key: str | None = Field(None, validation_alias="TOGETHER_API_KEY")
    ollama_base_url: str | None = Field(None, validation_alias="OLLAMA_BASE_URL")
    aws_region: str | None = Field(
        None, validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION"))
    aws_access_key_id: str | None = Field(None, validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: str | None = Field(None, validation_alias="AWS_SECRET_ACCESS_KEY")
    aws_session_token: str | None = Field(None, validation_alias="AWS_SESSION_TOKEN")
    azure_openai_api_key: str | None = Field(None, validation_alias="AZURE_OPENAI_API_KEY")
    azure_openai_resource: str | None = Field(None, validation_alias="AZURE_OPENAI_RESOURCE")
    azure_openai_endpoint: str | None = Field(None, validation_alias="AZURE_OPENAI_ENDPOINT")
    azure_openai_api_version: str = Field("2024-10-21", validation_alias="AZURE_OPENAI_API_VERSION")
    bedrock_base_url: str | None = Field(None, validation_alias="BEDROCK_BASE_URL")

    mock_fallback: bool | None = Field(None, validation_alias="MOCK_FALLBACK")
    log_prompts: bool = Field(False, validation_alias="LOG_PROMPTS")
    streaming_mode: Literal["sse", "buffered"] = Field("sse", validation_alias="STREAMING_MODE")
    request_deadline_s: float = Field(50.0, validation_alias="REQUEST_DEADLINE_S")
    provider_timeout_s: float = Field(25.0, validation_alias="PROVIDER_TIMEOUT_S")
    default_key_rpm: int = Field(60, validation_alias="DEFAULT_KEY_RPM")
    default_tenant_rpm: int = Field(600, validation_alias="DEFAULT_TENANT_RPM")
    cache_ttl_s: int = Field(300, validation_alias="CACHE_TTL_S")
    # Content moderation backend: 'local' heuristics (default) or 'openai' (needs OPENAI_API_KEY).
    moderation_provider: Literal["local", "openai"] = Field(
        "local", validation_alias="MODERATION_PROVIDER")
    otel_endpoint: str | None = Field(None, validation_alias="OTEL_EXPORTER_OTLP_ENDPOINT")

    # F5 limits & safety defaults (policies stored in DB can only tighten per-scope quotas)
    limits_enabled: bool = Field(True, validation_alias="LIMITS_ENABLED")
    limits_fail_open: bool = Field(True, validation_alias="LIMITS_FAIL_OPEN")
    limits_default_max_calls_per_run: int = Field(50, validation_alias="LIMITS_MAX_CALLS_PER_RUN")
    limits_default_max_tool_iterations: int = Field(
        25, validation_alias="LIMITS_MAX_TOOL_ITERATIONS")
    limits_default_max_run_duration_s: int = Field(
        3600, validation_alias="LIMITS_MAX_RUN_DURATION_S")
    limits_run_ttl_s: int = Field(86400, validation_alias="LIMITS_RUN_TTL_S")
    limits_loop_max_repeats: int = Field(20, validation_alias="LIMITS_LOOP_MAX_REPEATS")
    limits_loop_window_s: int = Field(60, validation_alias="LIMITS_LOOP_WINDOW_S")
    limits_loop_max_tool_repeats: int = Field(4, validation_alias="LIMITS_LOOP_MAX_TOOL_REPEATS")
    limits_consumer_threshold: int = Field(20, validation_alias="LIMITS_CONSUMER_THRESHOLD")
    limits_consumer_window_s: int = Field(300, validation_alias="LIMITS_CONSUMER_WINDOW_S")
    limits_consumer_cooldown_s: int = Field(60, validation_alias="LIMITS_CONSUMER_COOLDOWN_S")
    limits_max_provider_attempts: int = Field(3, validation_alias="LIMITS_MAX_PROVIDER_ATTEMPTS")
    limits_soft_limit_pct: int = Field(80, validation_alias="LIMITS_SOFT_LIMIT_PCT")
    limits_anomaly_spike_factor: float = Field(10.0, validation_alias="LIMITS_ANOMALY_FACTOR")
    limits_key_max_concurrent: int = Field(100, validation_alias="LIMITS_KEY_MAX_CONCURRENT")
    limits_max_embedding_inputs: int = Field(2048, validation_alias="LIMITS_MAX_EMBEDDING_INPUTS")
    # Comma-separated "k=v" pairs sent as headers on OTLP export (e.g. auth tokens).
    otel_headers: str | None = Field(None, validation_alias="OTEL_EXPORTER_OTLP_HEADERS")
    otel_service_name: str = Field("llm-gateway", validation_alias="OTEL_SERVICE_NAME")

    # UC55 secret references (env:/file:/vault:/awssm:) and UC56 master key
    secrets_ttl_s: float = Field(300.0, validation_alias="SECRETS_TTL_S", gt=0)
    secrets_file_allowed_dirs: str = Field(
        "", validation_alias="SECRETS_FILE_ALLOWED_DIRS")  # restricts API test-resolve only
    vault_addr: str | None = Field(None, validation_alias="VAULT_ADDR")
    vault_token: str | None = Field(None, validation_alias="VAULT_TOKEN")  # value or ref
    vault_mount: str = Field("secret", validation_alias="VAULT_MOUNT")
    vault_namespace: str | None = Field(None, validation_alias="VAULT_NAMESPACE")
    awssm_endpoint: str | None = Field(None, validation_alias="AWSSM_ENDPOINT")
    master_key: str | None = Field(None, validation_alias="GATEWAY_MASTER_KEY")  # value or ref
    master_key_id: str = Field("k1", validation_alias="GATEWAY_MASTER_KEY_ID")
    # Retired keys kept for decryption during rotation: "k0=ref-or-value,k-1=..."
    master_keys_previous: str | None = Field(None, validation_alias="GATEWAY_MASTER_KEYS_PREVIOUS")

    _refs: dict[str, str] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def _resolve_refs(self) -> Settings:
        """Resolve secret references for startup-critical values. Provider API keys stay as
        references and are resolved lazily (with rotation) by the provider factory."""
        from .secrets import SecretError, SecretResolver, SecretsConfig, is_ref, set_resolver

        resolver = SecretResolver(SecretsConfig.from_settings(self))
        for name in ("api_key_pepper", "jwt_secret", "database_url", "demo_api_key",
                     "admin_password", "master_key"):
            raw = getattr(self, name)
            if is_ref(raw):
                self._refs[name] = raw
                try:
                    setattr(self, name, resolver.resolve(raw))
                except SecretError as exc:
                    raise ConfigError(
                        f"Could not resolve secret reference for {name}: {exc.code}") from None
        for name in ("openai_api_key", "anthropic_api_key", "gemini_api_key", "mistral_api_key",
                     "groq_api_key", "together_api_key", "azure_openai_api_key",
                     "vault_token"):
            if is_ref(getattr(self, name)):
                self._refs[name] = getattr(self, name)
        set_resolver(resolver)
        return self

    @property
    def secret_refs(self) -> dict[str, str]:
        """Settings field -> raw reference string (never values)."""
        return dict(self._refs)

    def resolve_secret(self, value: str | None) -> str | None:
        """Resolve a (possibly reference) setting value lazily with TTL cache."""
        from .secrets import get_resolver

        return get_resolver().resolve(value) if value else value

    @model_validator(mode="after")
    def _check_secrets(self) -> Settings:
        if self.oidc_issuer and not (self.oidc_audience or "").strip():
            raise ConfigError("OIDC_AUDIENCE is required when OIDC_ISSUER is set")
        if self.allows_dev_secrets:
            return self
        where = ("Vercel" if self.is_vercel else f"environment '{self.environment}'")
        missing = [
            n for n, v in (("API_KEY_PEPPER", self.api_key_pepper),
                           ("JWT_SECRET", self.jwt_secret))
            if not v or _is_placeholder(v)
        ]
        if missing:
            raise ConfigError(
                f"Missing or placeholder required settings on {where}: {', '.join(missing)}")
        if len((self.jwt_secret or "").encode()) < MIN_JWT_SECRET_BYTES:
            raise ConfigError(f"JWT_SECRET must be at least {MIN_JWT_SECRET_BYTES} bytes")
        return self

    @property
    def allows_dev_secrets(self) -> bool:
        """Dev constants / placeholders are tolerated only in an explicit dev environment
        and never on Vercel."""
        return (self.environment.strip().lower() in DEV_ENVIRONMENTS
                and not self.is_vercel and os.environ.get("VERCEL_ENV") != "production")

    @property
    def effective_seed_demo_data(self) -> bool:
        if self.seed_demo_data is not None:
            return self.seed_demo_data
        return self.allows_dev_secrets

    @property
    def docs_enabled(self) -> bool:
        if self.enable_docs is not None:
            return self.enable_docs
        return not self.is_production

    @property
    def oidc_allowed_role_set(self) -> frozenset[str]:
        return frozenset(r.strip() for r in self.oidc_allowed_roles.replace(" ", ",").split(",")
                         if r.strip())

    @property
    def mock_fallback_implicit_in_production(self) -> bool:
        """Production with no provider keys and MOCK_FALLBACK unset: mock answers silently."""
        return (self.is_production and self.mock_fallback is None
                and not self.provider_key_present())

    @property
    def is_production(self) -> bool:
        return (self.environment.lower() in {"production", "prod"}
                or os.environ.get("VERCEL_ENV") == "production")

    @property
    def effective_trusted_proxy_hops(self) -> int:
        if self.trusted_proxy_hops is not None:
            return self.trusted_proxy_hops
        return 1 if self.is_vercel else 0

    @property
    def effective_pepper(self) -> str:
        """Configured pepper, else a fixed dev constant (never in production/Vercel)."""
        if self.api_key_pepper:
            return self.api_key_pepper
        if not self.allows_dev_secrets:
            raise ConfigError("API_KEY_PEPPER is required")
        return DEV_PEPPER

    @property
    def effective_jwt_secret(self) -> str:
        if self.jwt_secret:
            return self.jwt_secret
        if not self.allows_dev_secrets:
            raise ConfigError("JWT_SECRET is required")
        return DEV_JWT_SECRET

    @property
    def effective_mock_fallback(self) -> bool:
        """MOCK_FALLBACK if set, else True only when no provider key is configured."""
        if self.mock_fallback is not None:
            return self.mock_fallback
        return not self.provider_key_present()

    @property
    def is_vercel(self) -> bool:
        return bool(os.environ.get("VERCEL"))

    @property
    def ephemeral_storage(self) -> bool:
        return not self.database_url and self.is_vercel

    @property
    def effective_database_url(self) -> str:
        return resolve_database_url(self)

    @property
    def kv_backend(self) -> str:
        return "upstash" if (self.upstash_url and self.upstash_token) else "memory"

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    def provider_key_present(self) -> bool:
        return any((self.openai_api_key, self.anthropic_api_key, self.gemini_api_key,
                    self.mistral_api_key, self.groq_api_key, self.together_api_key,
                    self.azure_openai_api_key and (self.azure_openai_resource
                                                   or self.azure_openai_endpoint),
                    self.aws_access_key_id and self.aws_secret_access_key))


def resolve_database_url(settings: Settings) -> str:
    """DATABASE_URL, else ephemeral /tmp sqlite on Vercel, else local sqlite file."""
    if settings.database_url:
        url = settings.database_url
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url
    if settings.is_vercel:
        return EPHEMERAL_SQLITE_URL
    return "sqlite+aiosqlite:///./gateway.db"


@lru_cache
def get_settings() -> Settings:
    return Settings()
