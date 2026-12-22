"""SigV4 signer against vectors from the AWS sigv4 test suite (reproduced from the docs)."""
from __future__ import annotations

from datetime import UTC, datetime

from gateway.providers.aws_sigv4 import canonical_request, sign_request

AK = "AKIDEXAMPLE"
SK = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
NOW = datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC)
CRED = "Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request"


def _sign(method, url, headers=None, body=b""):
    return sign_request(method, url, headers, body, access_key=AK, secret_key=SK,
                        region="us-east-1", service="service", now=NOW)


def test_get_vanilla():
    h = _sign("GET", "https://example.amazonaws.com/")
    assert h["X-Amz-Date"] == "20150830T123600Z"
    assert h["Authorization"] == (
        f"AWS4-HMAC-SHA256 {CRED}, SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31")


def test_get_vanilla_canonical_request():
    creq, signed = canonical_request(
        "GET", "https://example.amazonaws.com/",
        {"host": "example.amazonaws.com", "x-amz-date": "20150830T123600Z"}, b"")
    assert signed == "host;x-amz-date"
    assert creq == ("GET\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\n"
                    "host;x-amz-date\n"
                    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")


def test_post_vanilla():
    h = _sign("POST", "https://example.amazonaws.com/")
    assert h["Authorization"].endswith(
        "Signature=5da7c1a2acd57cee7505fc6676e4e544621c30862966e37dddb68e92efbe5d6b")


def test_get_vanilla_query_order_key_case():
    h = _sign("GET", "https://example.amazonaws.com/?Param2=value2&Param1=value1")
    assert h["Authorization"].endswith(
        "Signature=b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500")


def test_post_x_www_form_urlencoded():
    h = _sign("POST", "https://example.amazonaws.com/",
              {"Content-Type": "application/x-www-form-urlencoded"}, b"Param1=value1")
    assert "SignedHeaders=content-type;host;x-amz-date" in h["Authorization"]
    assert h["Authorization"].endswith(
        "Signature=ff11897932ad3f4e8b18135d722051e5ac45fc38421b1da7b9d196a0fe09473a")


def test_session_token_is_signed_and_forwarded():
    h = sign_request("GET", "https://example.amazonaws.com/", None, b"", access_key=AK,
                     secret_key=SK, region="us-east-1", service="service",
                     session_token="TOKEN123", now=NOW)
    assert h["X-Amz-Security-Token"] == "TOKEN123"
    assert "x-amz-security-token" in h["Authorization"]
    assert SK not in str(h)


def test_path_is_double_encoded():
    creq, _ = canonical_request(
        "POST", "https://h.example.com/model/a.b%3A0/converse",
        {"host": "h.example.com", "x-amz-date": "20150830T123600Z"}, b"")
    assert creq.split("\n")[1] == "/model/a.b%253A0/converse"
