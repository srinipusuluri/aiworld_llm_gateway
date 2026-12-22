"""PII detection and redaction (pure functions, no I/O).

NOTE: regex-based PII detection is best-effort and is NOT compliance-grade (it will miss
names, addresses, free-form identifiers and obfuscated values, and may yield false
positives). Use it as defence in depth, not as a sole control for GDPR/HIPAA/PCI.
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from gateway.contracts.errors import GatewayError

PII_TYPES = [
    "AWS_KEY", "GENERIC_SECRET", "EMAIL", "IBAN", "CREDIT_CARD", "SSN", "IP", "DOB", "PHONE",
]  # also the overlap-resolution priority order


class PiiBlocked(GatewayError):
    def __init__(self, types: list[str] | None = None) -> None:
        self.types = sorted(types or [])
        msg = "Request blocked: contains PII"
        if self.types:
            msg += " (" + ", ".join(self.types) + ")"
        super().__init__("pii_blocked", msg)


class PiiFinding(BaseModel):
    type: str
    start: int
    end: int
    placeholder: str


class PiiResult(BaseModel):
    text: str
    findings: list[PiiFinding] = Field(default_factory=list)
    mapping: dict[str, str] = Field(default_factory=dict)  # placeholder -> original


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _valid_card(s: str) -> bool:
    digits = re.sub(r"[ -]", "", s)
    return 13 <= len(digits) <= 19 and digits.isdigit() and len(set(digits)) > 1 and _luhn(digits)


def _valid_iban(s: str) -> bool:
    v = s.replace(" ", "").upper()
    if not 15 <= len(v) <= 34:
        return False
    rearranged = v[4:] + v[:4]
    try:
        num = int("".join(str(int(c, 36)) for c in rearranged))
    except ValueError:
        return False
    return num % 97 == 1


def _valid_phone(s: str) -> bool:
    digits = re.sub(r"\D", "", s)
    if not 10 <= len(digits) <= 15:
        return False
    return bool(re.search(r"[ .()+-]", s))  # require formatting: bare digit runs are not phones


def _valid_ip(s: str) -> bool:
    return all(0 <= int(p) <= 255 for p in s.split("."))


# (type, compiled regex, validator, group index of the sensitive span)
_PATTERNS: list[tuple[str, re.Pattern[str], Any, int]] = [
    ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None, 0),
    (
        "GENERIC_SECRET",
        re.compile(
            r"\bsk-[A-Za-z0-9_-]{20,}"
            r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
            r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
            r"|\b[Bb]earer\s+[A-Za-z0-9._~+/=-]{24,}"
        ),
        None,
        0,
    ),
    (
        "EMAIL",
        re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
        None,
        0,
    ),
    (
        "IBAN",
        re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"),
        _valid_iban,
        0,
    ),
    ("CREDIT_CARD", re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])"), _valid_card, 0),
    (
        "SSN",
        re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"),
        None,
        0,
    ),
    (
        "IP",
        re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d]|\.\d)"),
        _valid_ip,
        0,
    ),
    (
        "DOB",
        re.compile(
            r"(?i)\b(?:dob|d\.o\.b\.?|date\s+of\s+birth|birth\s?date|born(?:\s+on)?)(?!\w)[\s:=-]{0,4}"
            r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
            r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
            r"|\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+\d{4})"
        ),
        None,
        1,
    ),
    (
        "PHONE",
        re.compile(
            r"(?<![\w.+-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?![\w-])"
        ),
        _valid_phone,
        0,
    ),
]


def _new_state() -> dict[str, Any]:
    return {"counters": {}, "values": {}, "mapping": {}}


def _placeholder(state: dict[str, Any], typ: str, value: str) -> str:
    key = f"{typ}\x00{value}"
    ph = state["values"].get(key)
    if ph is None:
        n = state["counters"].get(typ, 0) + 1
        state["counters"][typ] = n
        ph = f"[{typ}_{n}]"
        state["values"][key] = ph
        state["mapping"][ph] = value
    return ph


def _detect(text: str, types: set[str] | None) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str, int]] = []
    for prio, (typ, rx, validator, grp) in enumerate(_PATTERNS):
        if types is not None and typ not in types:
            continue
        for m in rx.finditer(text):
            if validator is not None and not validator(m.group(0)):
                continue
            s, e = m.span(grp)
            if s < 0 or e <= s:
                continue
            found.append((s, e, typ, prio))
    # resolve overlaps: earliest start, then higher priority, then longer
    found.sort(key=lambda f: (f[0], f[3], -(f[1] - f[0])))
    out: list[tuple[int, int, str]] = []
    last_end = -1
    for s, e, typ, _ in found:
        if s >= last_end:
            out.append((s, e, typ))
            last_end = e
    return out


def _norm_types(types: list[str] | None) -> set[str] | None:
    if not types:
        return None
    return {t.upper() for t in types}


def find_pii_spans(text: str, types: list[str] | None = None) -> list[tuple[int, int, str]]:
    """(start, end, type) of every PII match, overlaps resolved (used by stream holdback)."""
    return _detect(text, _norm_types(types))


_LITERAL_PH_RE = re.compile(r"\[([A-Z_]+_\d+)\]")


def neutralize_placeholders(text: str) -> str:
    """Break literal placeholder-looking input text (e.g. a user-typed '[EMAIL_1]') with a
    zero-width space so it can never be 'restored' to a value from this request's mapping.
    Only placeholders the gateway itself generates are restorable."""
    return _LITERAL_PH_RE.sub("[\u200b\\1]", text)


def redact_text(
    text: str, types: list[str] | None = None, state: dict[str, Any] | None = None
) -> PiiResult:
    """Redact PII; identical values map to the same placeholder when `state` is shared."""
    if state is None:
        state = _new_state()
    else:
        for k, v in _new_state().items():
            state.setdefault(k, v)
    spans = _detect(text, _norm_types(types))
    parts: list[str] = []
    findings: list[PiiFinding] = []
    mapping: dict[str, str] = {}
    pos = 0
    out_len = 0
    for s, e, typ in spans:
        original = text[s:e]
        ph = _placeholder(state, typ, original)
        parts.append(text[pos:s])
        out_len += s - pos
        parts.append(ph)
        findings.append(PiiFinding(type=typ, start=out_len, end=out_len + len(ph), placeholder=ph))
        out_len += len(ph)
        mapping[ph] = original
        pos = e
    parts.append(text[pos:])
    return PiiResult(text="".join(parts), findings=findings, mapping=mapping)


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _with(obj: Any, **updates: Any) -> Any:
    if isinstance(obj, dict):
        new = dict(obj)
        new.update(updates)
        return new
    return obj.model_copy(update=updates)


_TEXT_KEYS = {"description", "default", "enum", "examples", "example", "const", "title"}


def _walk_text(obj: Any, run: Any, in_text: bool = False) -> Any:
    """Redact strings under descriptive schema keys (names/types/$refs stay untouched)."""
    if isinstance(obj, str):
        return run(obj) if in_text else obj
    if isinstance(obj, list):
        return [_walk_text(v, run, in_text) for v in obj]
    if isinstance(obj, dict):
        return {k: _walk_text(v, run, in_text or k in _TEXT_KEYS) for k, v in obj.items()}
    return obj


def redact_request(
    msgs: list[Any], mode: str, types: list[str] | None = None,
    tools: list[Any] | None = None, response_format: dict[str, Any] | None = None,
) -> tuple[list[Any], list[Any] | None, dict[str, Any] | None, dict[str, int], dict[str, str]]:
    """Like redact_messages but also covers message `name`, tool definitions (descriptions,
    defaults) and response_format schema text. Returns
    (msgs, tools, response_format, counts, placeholder->original)."""
    if mode == "off":
        return list(msgs), tools, response_format, {}, {}
    if mode not in ("redact", "redact_restore", "block"):
        raise ValueError(f"unknown pii mode: {mode}")
    state = _new_state()
    counts: dict[str, int] = {}

    def run(text: str) -> str:
        res = redact_text(neutralize_placeholders(text), types, state)
        for f in res.findings:
            counts[f.type] = counts.get(f.type, 0) + 1
        return res.text

    out: list[Any] = []
    for msg in msgs:
        updates: dict[str, Any] = {}
        content = _get(msg, "content")
        if isinstance(content, str):
            updates["content"] = run(content)
        elif isinstance(content, list):
            new_parts = []
            for part in content:
                txt = _get(part, "text")
                if _get(part, "type") == "text" and isinstance(txt, str):
                    new_parts.append(_with(part, text=run(txt)))
                else:
                    new_parts.append(part)
            updates["content"] = new_parts
        nm = _get(msg, "name")
        if isinstance(nm, str) and nm:
            updates["name"] = run(nm)
        tcs = _get(msg, "tool_calls")
        if tcs:
            new_tcs = []
            for tc in tcs:
                fn = _get(tc, "function")
                if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                    new_tcs.append(_with(tc, function={**fn, "arguments": run(fn["arguments"])}))
                else:
                    new_tcs.append(tc)
            updates["tool_calls"] = new_tcs
        out.append(_with(msg, **updates) if updates else msg)

    new_tools = tools
    if tools:
        new_tools = []
        for t in tools:
            if isinstance(t, dict):
                new_tools.append(_walk_text(t, run))
            else:
                new_tools.append(t.__class__.model_validate(_walk_text(t.model_dump(), run)))
    new_rf = _walk_text(response_format, run) if response_format else response_format

    if mode == "block" and counts:
        raise PiiBlocked(list(counts))
    mapping = dict(state["mapping"]) if mode == "redact_restore" else {}
    return out, new_tools, new_rf, counts, mapping


def redact_messages(
    msgs: list[Any], mode: str, types: list[str] | None = None
) -> tuple[list[Any], dict[str, int], dict[str, str]]:
    """Return (new_msgs, counts_by_type, placeholder->original). Never mutates inputs."""
    out, _t, _rf, counts, mapping = redact_request(msgs, mode, types)
    return out, counts, mapping


_PH_RE = re.compile(r"\[[A-Z_]+_\d+\]")


def restore_pii(text: str, mapping: dict[str, str]) -> str:
    if not mapping or not text:
        return text
    return _PH_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)
