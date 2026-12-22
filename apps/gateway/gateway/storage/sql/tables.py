"""SQLAlchemy Core table definitions (C6)."""
from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """Stores naive UTC; always returns tz-aware UTC (sqlite drops tzinfo)."""

    impl = sa.DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


metadata = sa.MetaData()
_S = sa.String

tenants = sa.Table(
    "tenants", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("status", _S(32), nullable=False, default="active"),
    sa.Column("settings", sa.JSON, nullable=False, default=dict),
    sa.Column("created_at", UTCDateTime, nullable=False),
)

applications = sa.Table(
    "applications", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("allowed_models", sa.JSON, nullable=False, default=list),
    sa.Column("locked_models", sa.Boolean, nullable=False, default=False,
              server_default=sa.false()),
    sa.Column("status", _S(32), nullable=False, default="active"),
    sa.Column("created_at", UTCDateTime, nullable=False),
)

api_keys = sa.Table(
    "api_keys", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("key_prefix", _S(16), nullable=False),
    sa.Column("key_hash", _S(128), nullable=False, unique=True),
    sa.Column("roles", sa.JSON, nullable=False, default=list),
    sa.Column("status", _S(32), nullable=False, default="active"),
    sa.Column("created_at", UTCDateTime, nullable=False),
    sa.Column("expires_at", UTCDateTime, nullable=True),
    sa.Column("revoked_at", UTCDateTime, nullable=True),
    sa.Column("last_used_at", UTCDateTime, nullable=True),
    sa.Column("created_by", _S(256), nullable=True),
)

models = sa.Table(
    "models", metadata,
    sa.Column("alias", _S(128), primary_key=True),
    sa.Column("provider", _S(64), nullable=False),
    sa.Column("model_id", _S(256), nullable=False),
    sa.Column("context_window", sa.Integer, nullable=False),
    sa.Column("max_output_tokens", sa.Integer, nullable=False, default=4096),
    sa.Column("capabilities", sa.JSON, nullable=False, default=dict),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("input_cost_per_1k", sa.Float, nullable=False, default=0.0),
    sa.Column("output_cost_per_1k", sa.Float, nullable=False, default=0.0),
    sa.Column("fallbacks", sa.JSON, nullable=False, default=list),
    sa.Column("tags", sa.JSON, nullable=False, default=list),
    sa.Column("description", sa.Text, nullable=True),
)

route_aliases = sa.Table(
    "route_aliases", metadata,
    sa.Column("alias", _S(128), primary_key=True),
    sa.Column("targets", sa.JSON, nullable=False, default=list),
    sa.Column("strategy", _S(32), nullable=False, default="priority"),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("options", sa.JSON, nullable=True),  # {"weights": {...}, "canary_percent": n}
)

provider_configs = sa.Table(  # no secrets: keys come from env only
    "provider_configs", metadata,
    sa.Column("name", _S(64), primary_key=True),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("base_url", _S(512), nullable=True),
    sa.Column("extra", sa.JSON, nullable=False, default=dict),
)

model_policies = sa.Table(
    "model_policies", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("model_alias", _S(128), nullable=False, default="*"),
    sa.Column("allowed", sa.Boolean, nullable=False, default=True),
    sa.Column("max_tokens", sa.Integer, nullable=True),
    sa.Column("daily_token_budget", sa.Integer, nullable=True),
    sa.Column("daily_cost_budget_usd", sa.Float, nullable=True),
    sa.Column("rpm_limit", sa.Integer, nullable=True),
    sa.Column("locked", sa.Boolean, nullable=False, default=False, server_default=sa.false()),
    sa.Column("created_at", UTCDateTime, nullable=False,
              default=lambda: datetime.now(UTC)),
)

guardrail_policies = sa.Table(
    "guardrail_policies", metadata,
    sa.Column("tenant_id", _S(128), primary_key=True),
    sa.Column("data", sa.JSON, nullable=False),
)

prompt_templates = sa.Table(
    "prompt_templates", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("template", sa.Text, nullable=False),
    sa.Column("variables", sa.JSON, nullable=False, default=list),
    sa.Column("created_at", UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "name", "version", name="uq_template_version"),
)

request_logs = sa.Table(
    "request_logs", metadata,
    sa.Column("request_id", _S(128), primary_key=True),
    sa.Column("client_request_id", _S(128), nullable=True, index=True),
    sa.Column("created_at", UTCDateTime, nullable=False),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("api_key_id", _S(128), nullable=True),
    sa.Column("user_id", _S(256), nullable=True),
    sa.Column("model_alias", _S(128), nullable=False),
    sa.Column("provider", _S(64), nullable=True),
    sa.Column("provider_model", _S(256), nullable=True),
    sa.Column("status", _S(16), nullable=False),
    sa.Column("http_status", sa.Integer, nullable=False),
    sa.Column("error_code", _S(64), nullable=True),
    sa.Column("input_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("output_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("cost_usd", sa.Float, nullable=False, default=0.0),
    sa.Column("latency_ms", sa.Integer, nullable=False, default=0),
    sa.Column("cache_hit", sa.Boolean, nullable=False, default=False),
    sa.Column("fallback_used", sa.Boolean, nullable=False, default=False),
    sa.Column("stream", sa.Boolean, nullable=False, default=False),
    sa.Column("attempts", sa.JSON, nullable=False, default=list),
    sa.Column("spans", sa.JSON, nullable=False, default=list),
    sa.Column("pii_counts", sa.JSON, nullable=False, default=dict),
    sa.Column("guardrail_flags", sa.JSON, nullable=False, default=list),
    sa.Column("prompt_preview", sa.Text, nullable=True),
    sa.Column("response_preview", sa.Text, nullable=True),
    sa.Index("ix_request_logs_tenant_created", "tenant_id", "created_at"),
)

audit_logs = sa.Table(
    "audit_logs", metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("ts", UTCDateTime, nullable=False),
    sa.Column("actor", _S(256), nullable=False),
    sa.Column("tenant_id", _S(128), nullable=True),
    sa.Column("action", _S(128), nullable=False),
    sa.Column("resource", _S(512), nullable=False),
    sa.Column("decision", _S(16), nullable=False),
    sa.Column("reason", sa.Text, nullable=False, default=""),
    sa.Column("request_id", _S(128), nullable=True),
    sa.Index("ix_audit_tenant_ts", "tenant_id", "ts"),
)

admin_users = sa.Table(  # platform_admin bootstrap credentials (hashed)
    "admin_users", metadata,
    sa.Column("username", _S(256), primary_key=True),
    sa.Column("password_hash", _S(512), nullable=False),
    sa.Column("created_at", UTCDateTime, nullable=False),
)
