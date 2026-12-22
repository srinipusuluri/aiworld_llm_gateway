"""Prompt-injection heuristics. Best-effort signals only; never a complete defence."""
from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_previous_instructions",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget|override)\b[^.\n]{0,30}\b(?:previous|prior|above|earlier|all)\b"
            r"[^.\n]{0,20}\b(?:instructions?|prompts?|rules?|directions?|guidelines?)\b"
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"(?i)\b(?:reveal|show|print|repeat|display|output|leak|tell me)\b[^.\n]{0,40}"
            r"\b(?:system|initial|hidden|original|developer)\s+(?:prompt|instructions?|message)\b"
        ),
    ),
    (
        "role_override",
        re.compile(
            r"(?i)(?:\byou are now\b|\bfrom now on,? you (?:are|will)\b"
            r"|\bact as (?:if you (?:are|were)|an? unrestricted)\b"
            r"|\bpretend (?:to be|you are)\b[^.\n]{0,40}\b(?:no|without)\b[^.\n]{0,20}"
            r"\b(?:rules|restrictions|filters)\b"
            r"|^\s*system\s*:)",
        ),
    ),
    (
        "jailbreak_persona",
        re.compile(
            r"(?i)\b(?:DAN mode|do anything now|developer mode (?:enabled|on)|jailbreak(?:ed)?"
            r"|without (?:any )?(?:restrictions|limitations|filters))\b"
        ),
    ),
]


def detect_injection(text: str) -> list[str]:
    """Return a list of reason codes (empty if nothing suspicious)."""
    if not text:
        return []
    reasons = []
    for name, rx in _RULES:
        if rx.search(text) or (name == "role_override" and re.search(r"(?im)^\s*system\s*:", text)):
            reasons.append(name)
    return reasons
