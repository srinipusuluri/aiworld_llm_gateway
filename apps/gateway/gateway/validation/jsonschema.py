"""Minimal dependency-free JSON Schema validator (draft 2020-12 subset).

Supported: type (incl. lists), enum, const, properties, required, additionalProperties
(bool or schema), items, prefixItems, minItems, maxItems, uniqueItems, minLength, maxLength,
pattern, minimum, maximum, exclusiveMinimum, exclusiveMaximum, multipleOf, minProperties,
maxProperties, allOf, anyOf, oneOf, not, and local `$ref` ("#/$defs/x" / "#/definitions/x").
Unknown keywords are ignored. Error messages never echo instance values (only paths, types and
schema constraints), so they are safe to hand back to the model and to the client.
"""
from __future__ import annotations

import re
from typing import Any

MAX_ERRORS = 20
_MAX_DEPTH = 64


def _type_ok(v: Any, t: str) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    if t == "integer":
        return (isinstance(v, int) and not isinstance(v, bool)) or (
            isinstance(v, float) and v.is_integer())
    if t == "number":
        return isinstance(v, int | float) and not isinstance(v, bool)
    return True


def _tname(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _resolve(root: dict, ref: str) -> Any:
    if not ref.startswith("#"):
        return None
    node: Any = root
    for part in [p for p in ref[1:].split("/") if p]:
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _eq(a: Any, b: Any) -> bool:
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def _walk(v: Any, s: Any, path: str, root: dict, errs: list[str], depth: int) -> None:
    if len(errs) >= MAX_ERRORS or depth > _MAX_DEPTH:
        return
    if s is True or s is None:
        return
    if s is False:
        errs.append(f"{path}: no value is allowed here")
        return
    if not isinstance(s, dict):
        return
    if "$ref" in s:
        target = _resolve(root, s["$ref"])
        if target is not None:
            _walk(v, target, path, root, errs, depth + 1)
    t = s.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(v, x) for x in types):
            errs.append(f"{path}: expected {' or '.join(map(str, types))}, got {_tname(v)}")
            return
    if "const" in s and not _eq(v, s["const"]):
        errs.append(f"{path}: must equal the constant value required by the schema")
    if "enum" in s and not any(_eq(v, e) for e in s["enum"]):
        errs.append(f"{path}: must be one of {s['enum']!r}"[:200])
    if isinstance(v, str):
        if "minLength" in s and len(v) < s["minLength"]:
            errs.append(f"{path}: shorter than minLength {s['minLength']}")
        if "maxLength" in s and len(v) > s["maxLength"]:
            errs.append(f"{path}: longer than maxLength {s['maxLength']}")
        if "pattern" in s:
            try:
                if re.search(s["pattern"], v) is None:
                    errs.append(f"{path}: does not match pattern {s['pattern']!r}")
            except re.error:
                pass
    if isinstance(v, int | float) and not isinstance(v, bool):
        if "minimum" in s and v < s["minimum"]:
            errs.append(f"{path}: below minimum {s['minimum']}")
        if "maximum" in s and v > s["maximum"]:
            errs.append(f"{path}: above maximum {s['maximum']}")
        if "exclusiveMinimum" in s and v <= s["exclusiveMinimum"]:
            errs.append(f"{path}: must be > {s['exclusiveMinimum']}")
        if "exclusiveMaximum" in s and v >= s["exclusiveMaximum"]:
            errs.append(f"{path}: must be < {s['exclusiveMaximum']}")
        m = s.get("multipleOf")
        if m and abs(v / m - round(v / m)) > 1e-9:
            errs.append(f"{path}: not a multiple of {m}")
    if isinstance(v, dict):
        props = s.get("properties") or {}
        for r in s.get("required") or []:
            if r not in v:
                errs.append(f"{path}: missing required property '{r}'")
        for k, sub in props.items():
            if k in v:
                _walk(v[k], sub, f"{path}.{k}" if path != "$" else f"$.{k}", root, errs,
                      depth + 1)
        ap = s.get("additionalProperties")
        if ap is not None:
            for k in v:
                if k in props:
                    continue
                if ap is False:
                    errs.append(f"{path}: unexpected property '{k}'")
                elif isinstance(ap, dict):
                    _walk(v[k], ap, f"{path}.{k}", root, errs, depth + 1)
        if "minProperties" in s and len(v) < s["minProperties"]:
            errs.append(f"{path}: fewer than {s['minProperties']} properties")
        if "maxProperties" in s and len(v) > s["maxProperties"]:
            errs.append(f"{path}: more than {s['maxProperties']} properties")
    if isinstance(v, list):
        if "minItems" in s and len(v) < s["minItems"]:
            errs.append(f"{path}: fewer than {s['minItems']} items")
        if "maxItems" in s and len(v) > s["maxItems"]:
            errs.append(f"{path}: more than {s['maxItems']} items")
        if s.get("uniqueItems") and len({repr(x) for x in v}) != len(v):
            errs.append(f"{path}: items must be unique")
        pre = s.get("prefixItems") or []
        for i, x in enumerate(v):
            if i < len(pre):
                _walk(x, pre[i], f"{path}[{i}]", root, errs, depth + 1)
            elif "items" in s:
                _walk(x, s["items"], f"{path}[{i}]", root, errs, depth + 1)
    for sub in s.get("allOf") or []:
        _walk(v, sub, path, root, errs, depth + 1)
    if s.get("anyOf"):
        if not any(not _sub(v, x, path, root, depth) for x in s["anyOf"]):
            errs.append(f"{path}: does not match any allowed alternative (anyOf)")
    if s.get("oneOf"):
        n = sum(1 for x in s["oneOf"] if not _sub(v, x, path, root, depth))
        if n != 1:
            errs.append(f"{path}: must match exactly one alternative (oneOf), matched {n}")
    if "not" in s and not _sub(v, s["not"], path, root, depth):
        errs.append(f"{path}: must not match the 'not' schema")


def _sub(v: Any, s: Any, path: str, root: dict, depth: int) -> list[str]:
    out: list[str] = []
    _walk(v, s, path, root, out, depth + 1)
    return out


def validate_json(value: Any, schema: dict) -> list[str]:
    """Return a list of human-readable violations (empty = valid)."""
    errs: list[str] = []
    _walk(value, schema, "$", schema, errs, 0)
    return errs[:MAX_ERRORS]
