"""Minimal JSON-schema validator (subset) for tool arguments. No $ref, no remote lookups."""
from __future__ import annotations

import re
from typing import Any

MAX_DEPTH = 12
MAX_PATTERN_LEN = 200
MAX_PATTERN_SUBJECT = 10_000
_SUPPORTED = {"type", "properties", "required", "additionalProperties", "items", "enum", "const",
              "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength",
              "maxLength", "pattern", "minItems", "maxItems", "description", "title", "default",
              "anyOf", "oneOf", "format", "examples"}
_TYPES = {"object", "string", "number", "integer", "boolean", "array", "null"}


def check_schema(schema: Any, depth: int = 0) -> None:
    """Raise ValueError if the schema uses unsupported keywords or is malformed."""
    if depth > MAX_DEPTH:
        raise ValueError("schema too deeply nested")
    if not isinstance(schema, dict):
        raise ValueError("schema must be an object")
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise ValueError(f"unsupported schema keyword(s): {sorted(unknown)}")
    ty = schema.get("type")
    for x in (ty if isinstance(ty, list) else [ty] if ty is not None else []):
        if x not in _TYPES:
            raise ValueError(f"unknown type {x!r}")
    pat = schema.get("pattern")
    if pat is not None:
        if not isinstance(pat, str) or len(pat) > MAX_PATTERN_LEN:
            raise ValueError("pattern too long")
        try:
            re.compile(pat)
        except re.error as exc:
            raise ValueError(f"invalid pattern: {exc}") from exc
    for sub in (schema.get("properties") or {}).values():
        check_schema(sub, depth + 1)
    if isinstance(schema.get("items"), dict):
        check_schema(schema["items"], depth + 1)
    if isinstance(schema.get("additionalProperties"), dict):
        check_schema(schema["additionalProperties"], depth + 1)
    for key in ("anyOf", "oneOf"):
        for sub in schema.get(key) or []:
            check_schema(sub, depth + 1)


def _type_ok(value: Any, ty: str) -> bool:
    if ty == "object":
        return isinstance(value, dict)
    if ty == "array":
        return isinstance(value, list)
    if ty == "string":
        return isinstance(value, str)
    if ty == "boolean":
        return isinstance(value, bool)
    if ty == "null":
        return value is None
    if ty == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or \
            (isinstance(value, float) and value.is_integer())
    if ty == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def validate(value: Any, schema: dict, path: str = "$", depth: int = 0) -> list[str]:
    """Return a list of human-readable errors (empty = valid)."""
    errs: list[str] = []
    if depth > MAX_DEPTH:
        return [f"{path}: too deeply nested"]
    ty = schema.get("type")
    if ty is not None:
        types = ty if isinstance(ty, list) else [ty]
        if not any(_type_ok(value, x) for x in types):
            return [f"{path}: expected {'|'.join(types)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: must be one of {schema['enum']}")
    if "const" in schema and value != schema["const"]:
        errs.append(f"{path}: must equal {schema['const']!r}")
    if isinstance(value, bool):
        pass
    elif isinstance(value, (int, float)):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: must be <= {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errs.append(f"{path}: must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errs.append(f"{path}: must be < {schema['exclusiveMaximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: longer than {schema['maxLength']}")
        pat = schema.get("pattern")
        if pat and not re.search(pat, value[:MAX_PATTERN_SUBJECT]):
            errs.append(f"{path}: does not match pattern")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path}: more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            for i, v in enumerate(value):
                errs += validate(v, schema["items"], f"{path}[{i}]", depth + 1)
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for req in schema.get("required") or []:
            if req not in value:
                errs.append(f"{path}.{req}: required")
        for k, v in value.items():
            if k in props:
                errs += validate(v, props[k], f"{path}.{k}", depth + 1)
            else:
                ap = schema.get("additionalProperties", True)
                if ap is False:
                    errs.append(f"{path}.{k}: unexpected property")
                elif isinstance(ap, dict):
                    errs += validate(v, ap, f"{path}.{k}", depth + 1)
    for key, need_all in (("anyOf", False), ("oneOf", True)):
        subs = schema.get(key)
        if subs:
            ok = sum(1 for s in subs if not validate(value, s, path, depth + 1))
            if (ok != 1) if need_all else (ok == 0):
                errs.append(f"{path}: does not satisfy {key}")
    return errs
