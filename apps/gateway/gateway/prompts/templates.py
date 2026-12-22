"""Tenant prompt templates: lookup, `{{var}}` substitution, system-message injection.

Placement rule: the rendered template is PREPENDED as a system message; any system messages
supplied by the client are kept after it (the template cannot be silently overridden, but the
client can still add context).
"""
from __future__ import annotations

import re
from typing import Any

from ..contracts.chat import ChatMessage
from ..contracts.errors import GatewayError

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_MAX_VAR_LEN = 20000


def parse_template_ref(ref: str) -> tuple[str, int | None]:
    name, sep, ver = ref.partition("@")
    name = name.strip()
    if not name:
        raise GatewayError("invalid_request", "prompt_template name is empty")
    if not sep:
        return name, None
    try:
        version = int(ver)
    except ValueError:
        raise GatewayError("invalid_request", f"invalid prompt_template version '{ver}'") from None
    if version < 1:
        raise GatewayError("invalid_request", "prompt_template version must be >= 1")
    return name, version


def template_variables(template: str) -> list[str]:
    return list(dict.fromkeys(_VAR_RE.findall(template)))


def render_template(template: str, variables: dict[str, str]) -> str:
    """Single-pass substitution (substituted values are never re-expanded)."""
    missing = [v for v in template_variables(template) if v not in variables]
    if missing:
        raise GatewayError("invalid_request",
                           "Missing template variables: " + ", ".join(missing))
    for k, v in variables.items():
        if len(str(v)) > _MAX_VAR_LEN:
            raise GatewayError("invalid_request", f"Template variable '{k}' is too large")
    return _VAR_RE.sub(lambda m: str(variables[m.group(1)]), template)


async def apply_prompt_template(store: Any, tenant_id: str, ref: str, variables: dict[str, str],
                                messages: list[ChatMessage]) -> list[ChatMessage]:
    name, version = parse_template_ref(ref)
    tpl = await store.templates.get(tenant_id, name, version)
    if tpl is None:
        label = f"{name}@{version}" if version else name
        raise GatewayError("template_not_found", f"Prompt template '{label}' not found")
    text = render_template(tpl.template, variables)
    return [ChatMessage(role="system", content=text), *messages]
