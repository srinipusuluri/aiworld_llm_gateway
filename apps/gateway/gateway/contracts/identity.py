"""C1 Identity."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

Role = Literal["platform_admin", "tenant_admin", "developer", "app", "viewer"]
AuthMethod = Literal["api_key", "jwt", "oidc"]


class Identity(BaseModel):
    model_config = ConfigDict(frozen=True)

    subject: str
    user_id: str | None = None
    tenant_id: str  # ALWAYS from key record / token claim, never request body
    application_id: str | None = None
    api_key_id: str | None = None
    roles: frozenset[str] = frozenset()
    auth_method: AuthMethod
    acting_tenant_id: str | None = None  # only platform_admin via X-Gateway-Tenant

    @model_validator(mode="after")
    def _acting_tenant_requires_platform_admin(self) -> Identity:
        if self.acting_tenant_id is not None and "platform_admin" not in self.roles:
            raise ValueError("acting_tenant_id requires the platform_admin role")
        return self

    @property
    def effective_tenant_id(self) -> str:
        return self.acting_tenant_id or self.tenant_id
