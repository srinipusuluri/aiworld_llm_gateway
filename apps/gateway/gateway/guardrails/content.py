"""Content-policy checks on inputs and outputs."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from gateway.contracts.policy import GuardrailPolicy
from gateway.guardrails.injection import detect_injection
from gateway.guardrails.pii import redact_text
from gateway.guardrails.tokens import message_text


class GuardrailVerdict(BaseModel):
    action: Literal["allow", "flag", "block"] = "allow"
    reasons: list[str] = Field(default_factory=list)


def _blocked_hits(text: str, terms: list[str]) -> list[str]:
    low = text.lower()
    return [t for t in terms if t and t.lower() in low]


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def check_input(msgs: list[Any], policy: GuardrailPolicy | None) -> GuardrailVerdict:
    policy = policy or GuardrailPolicy(tenant_id="")
    texts = [message_text(m) for m in msgs]
    full = "\n".join(texts)
    block: list[str] = []
    flag: list[str] = []
    if len(full) > policy.max_input_chars:
        block.append("input_too_large")
    if _blocked_hits(full, policy.blocked_terms):
        block.append("blocked_term")
    if policy.injection_detection:
        for m, t in zip(msgs, texts, strict=True):
            if _get(m, "role") in ("user", "tool"):
                flag.extend(f"injection:{r}" for r in detect_injection(t))
    if block:
        return GuardrailVerdict(action="block", reasons=block + flag)
    if flag:
        return GuardrailVerdict(action="flag", reasons=list(dict.fromkeys(flag)))
    return GuardrailVerdict()


def check_output(text: str, policy: GuardrailPolicy | None) -> GuardrailVerdict:
    policy = policy or GuardrailPolicy(tenant_id="")
    if _blocked_hits(text, policy.blocked_terms):
        return GuardrailVerdict(action="block", reasons=["blocked_term"])
    if policy.output_pii_redaction:
        types = sorted({f.type for f in redact_text(text, policy.pii_types or None).findings})
        if types:
            return GuardrailVerdict(action="flag", reasons=[f"pii:{t}" for t in types])
    return GuardrailVerdict()
