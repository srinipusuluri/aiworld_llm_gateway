"""C7 role -> permission mapping."""
from __future__ import annotations

from collections.abc import Iterable

PLATFORM_ONLY_PERMISSIONS: frozenset[str] = frozenset(
    {"tenants:manage", "models:manage", "providers:read", "secrets:manage"})

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "platform_admin": frozenset({"*"}),
    "tenant_admin": frozenset({
        "chat:invoke", "models:read", "keys:manage", "applications:manage",
        "policies:manage", "guardrails:manage", "templates:manage", "usage:read",
        "logs:read", "audit:read", "tools:invoke", "tools:approve", "tools:manage",
        "tools:read", "rag:manage", "rag:read", "limits:read", "limits:manage",
        "evals:read", "evals:manage", "governance:manage", "config:read", "config:draft",
        "config:manage", "config:publish", "byok:manage"}),
    "developer": frozenset({
        "chat:invoke", "models:read", "templates:manage", "usage:read", "logs:read",
        "tools:invoke", "tools:read", "rag:manage", "rag:read", "limits:read",
        "evals:read", "evals:manage", "config:read", "config:draft"}),
    "app": frozenset({"chat:invoke", "models:read", "tools:invoke", "tools:read", "rag:read"}),
    "viewer": frozenset({"models:read", "usage:read", "logs:read", "tools:read", "rag:read",
                         "limits:read", "evals:read",
                         "config:read"}),
}

ALL_PERMISSIONS: frozenset[str] = frozenset(
    set().union(*ROLE_PERMISSIONS.values()) - {"*"}) | PLATFORM_ONLY_PERMISSIONS


def has_permission(roles: Iterable[str], perm: str) -> bool:
    for role in roles:
        granted = ROLE_PERMISSIONS.get(role)
        if granted and ("*" in granted or perm in granted):
            return True
    return False
