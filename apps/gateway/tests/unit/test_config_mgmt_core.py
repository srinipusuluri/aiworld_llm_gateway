from __future__ import annotations

from datetime import UTC, datetime, timedelta

from gateway.config_mgmt.core import diff_docs, diff_versions, strip_secrets
from gateway.storage.sql.config_store import app_bucket, content_hash, rollout_applies


def test_diff_ops_and_readable():
    ops = diff_docs({"a": 1, "b": 2, "c": 3}, {"a": 1, "b": 5, "d": 4})
    assert {(o["op"], o["path"]) for o in ops} == {
        ("replace", "/b"), ("remove", "/c"), ("add", "/d")}
    assert any("/b: 2 -> 5" in o["text"] for o in ops)
    assert diff_versions(None, {"x": 1})[0]["op"] == "create"
    assert diff_versions({"x": 1}, None)[0]["op"] == "delete"
    assert diff_docs({"x": [1]}, {"x": [1]}) == []


def test_hash_stable_and_order_independent():
    assert content_hash({"a": 1, "b": 2}) == content_hash({"b": 2, "a": 1})
    assert content_hash({"a": 1}) != content_hash({"a": 2})


def test_strip_secrets_keeps_max_tokens():
    out = strip_secrets({"max_tokens": 5, "api_key": "x", "n": {"client_secret": "y", "ok": 1}})
    assert out == {"max_tokens": 5, "n": {"ok": 1}}


def test_rollout_applies():
    now = datetime.now(UTC)
    assert rollout_applies("scheduled", {"activate_at": (now - timedelta(1)).isoformat()},
                           None, now)
    assert not rollout_applies("scheduled", {"activate_at": (now + timedelta(1)).isoformat()},
                               "a", now)
    assert rollout_applies("staged", {"apps": ["a"]}, "a", now)
    assert not rollout_applies("staged", {"apps": ["a"]}, "b", now)
    assert not rollout_applies("staged", {"apps": ["a"]}, None, now)
    assert rollout_applies("staged", {"percent": 100}, "zzz", now)
    assert not rollout_applies("staged", {"percent": 0.0001}, "zzz", now) or app_bucket("zzz") == 0
    assert not rollout_applies("draft", {}, "a", now)
