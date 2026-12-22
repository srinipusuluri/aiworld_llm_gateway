"""Unit tests: schema validator, safe calculator, SSRF guard."""
from __future__ import annotations

import pytest

from gateway.contracts.errors import GatewayError
from gateway.tools import ssrf
from gateway.tools.builtin import safe_eval
from gateway.tools.schema import check_schema, validate

SCHEMA = {"type": "object", "required": ["a"], "additionalProperties": False,
          "properties": {"a": {"type": "integer", "minimum": 1, "maximum": 5},
                         "b": {"type": "string", "enum": ["x", "y"]},
                         "c": {"type": "array", "items": {"type": "string"}, "maxItems": 2}}}


def test_validate_ok_and_errors():
    assert validate({"a": 3, "b": "x", "c": ["q"]}, SCHEMA) == []
    assert validate({}, SCHEMA)
    assert validate({"a": "3"}, SCHEMA)
    assert validate({"a": True}, SCHEMA)  # bool is not an integer
    assert validate({"a": 9}, SCHEMA)
    assert validate({"a": 1, "b": "z"}, SCHEMA)
    assert validate({"a": 1, "zzz": 1}, SCHEMA)
    assert validate({"a": 1, "c": ["a", "b", "c"]}, SCHEMA)


def test_check_schema_rejects_unsupported():
    with pytest.raises(ValueError):
        check_schema({"$ref": "http://evil"})
    with pytest.raises(ValueError):
        check_schema({"pattern": "(" })
    with pytest.raises(ValueError):
        check_schema({"pattern": "a" * 500})


@pytest.mark.parametrize("expr,val", [("2+3*4", 14), ("(2+3)*4", 20), ("-2**2", -4),
                                      ("10/4", 2.5), ("7//2", 3), ("7%4", 3)])
def test_calculator(expr, val):
    assert safe_eval(expr) == val


@pytest.mark.parametrize("expr", ["__import__('os').system('id')", "open('/etc/passwd')",
                                  "(1).__class__", "2**9999", "1/0", "a+1", "[1]*10",
                                  "9"*300, "lambda: 1", "'a'*10"])
def test_calculator_rejects(expr):
    with pytest.raises(ValueError):
        safe_eval(expr)


@pytest.mark.parametrize("url", [
    "http://example.com/x", "https://localhost/x", "https://127.0.0.1/x",
    "https://169.254.169.254/latest", "https://10.0.0.5/", "https://[::1]/",
    "https://user:pw@example.com/", "https://example.com:8443/", "https://svc.internal/"])
def test_ssrf_syntax_blocked(url):
    with pytest.raises(GatewayError) as e:
        ssrf.check_url_syntax(url)
    assert e.value.code == "ssrf_blocked"


async def test_ssrf_dns_rebinding_to_private(monkeypatch):
    async def fake(host):
        return ["93.184.216.34", "10.1.2.3"]
    monkeypatch.setattr(ssrf, "resolve_host", fake)
    with pytest.raises(GatewayError):
        await ssrf.check_url("https://evil.example.com/")


async def test_ssrf_public_ok_and_allowlist(monkeypatch):
    async def fake(host):
        return ["93.184.216.34"]
    monkeypatch.setattr(ssrf, "resolve_host", fake)
    assert await ssrf.check_url("https://api.example.com/x") == "api.example.com"
    with pytest.raises(GatewayError):
        await ssrf.check_url("https://api.example.com/x", ["*.other.com"])
