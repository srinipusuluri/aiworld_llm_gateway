from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
import sqlalchemy as sa

from gateway.contracts.policy import GuardrailPolicy
from gateway.storage.seed import create_api_key
from gateway.storage.sql.batch_store import batch_job_items
from tests.integration.chat_helpers import body, build_app, hdr, mock_adapter


def items(n, model="mock-echo", prefix="item"):
    return [{"custom_id": f"{prefix}-{i}", "body": body(model, f"text {i}")} for i in range(n)]


@pytest_asyncio.fixture
async def other_key(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="globex", application_id=None,
                                  name="b")
    return raw


async def test_ordering_and_totals(client, demo_api_key):
    r = await client.post("/v1/batch/chat", json={"requests": items(6), "concurrency": 3},
                          headers=hdr(demo_api_key))
    assert r.status_code == 200, r.text
    j = r.json()
    assert [x["custom_id"] for x in j["results"]] == [f"item-{i}" for i in range(6)]
    assert [x["response"]["choices"][0]["message"]["content"] for x in j["results"]] == [
        f"Echo: text {i}" for i in range(6)]
    t = j["totals"]
    assert t["total"] == 6 and t["succeeded"] == 6 and t["failed"] == 0 and t["skipped"] == 0
    assert t["total_tokens"] == t["prompt_tokens"] + t["completion_tokens"] > 0


async def test_requests_are_logged(client, store, demo_api_key):
    # concurrency 1: the in-memory test SQLite shares ONE connection, so overlapping log
    # transactions can drop rows (a test-DB artifact; Postgres uses NullPool).
    r = await client.post("/v1/batch/chat", json={"requests": items(3), "concurrency": 1},
                          headers=hdr(demo_api_key))
    rid = r.json()["results"][0]["response"]["gateway"]["request_id"]
    rec = await store.logs.get(rid, "acme")
    assert rec is not None and rec.status == "success"


async def test_concurrency_bounded(client, app, demo_api_key):
    adapter = mock_adapter(app)
    orig = adapter.chat
    state = {"cur": 0, "max": 0}

    async def slow(preq):
        state["cur"] += 1
        state["max"] = max(state["max"], state["cur"])
        await asyncio.sleep(0.05)
        try:
            return await orig(preq)
        finally:
            state["cur"] -= 1
    adapter.chat = slow
    r = await client.post("/v1/batch/chat", json={"requests": items(12), "concurrency": 3},
                          headers=hdr(demo_api_key))
    assert r.status_code == 200 and r.json()["totals"]["succeeded"] == 12
    assert state["max"] == 3


async def test_partial_failure(client, demo_api_key):
    reqs = items(4)
    reqs[1]["body"]["model"] = "nope"
    reqs[2]["body"]["model"] = "premium"
    r = await client.post("/v1/batch/chat", json={"requests": reqs}, headers=hdr(demo_api_key))
    j = r.json()
    assert r.status_code == 200
    assert [x["status"] for x in j["results"]] == ["success", "error", "error", "success"]
    assert j["results"][1]["error"]["code"] == "model_not_found"
    assert j["results"][1]["http_status"] == 404
    assert j["results"][2]["error"]["code"] == "model_not_allowed"
    assert j["totals"]["succeeded"] == 2 and j["totals"]["failed"] == 2


async def test_stop_on_error(client, demo_api_key):
    reqs = items(4)
    reqs[1]["body"]["model"] = "nope"
    r = await client.post("/v1/batch/chat", json={"requests": reqs, "concurrency": 1,
                                                  "stop_on_error": True},
                          headers=hdr(demo_api_key))
    st = [x["status"] for x in r.json()["results"]]
    assert st == ["success", "error", "skipped_error", "skipped_error"]
    assert r.json()["totals"]["skipped"] == 2


async def test_validation_limits(client, demo_api_key):
    h = hdr(demo_api_key)
    r = await client.post("/v1/batch/chat", json={"requests": items(51)}, headers=h)
    assert r.status_code == 400
    r = await client.post("/v1/batch/chat", json={"requests": items(2), "concurrency": 9},
                          headers=h)
    assert r.status_code == 400
    dup = items(2)
    dup[1]["custom_id"] = "item-0"
    r = await client.post("/v1/batch/chat", json={"requests": dup}, headers=h)
    assert r.status_code == 400 and "duplicate" in r.json()["error"]["message"]
    bad = items(1)
    bad[0]["body"] = {"model": "mock-echo"}
    r = await client.post("/v1/batch/chat", json={"requests": bad}, headers=h)
    assert r.status_code == 400 and "requests[0]" in r.json()["error"]["message"]
    r = await client.post("/v1/batch/chat", json={"requests": items(1)})
    assert r.status_code == 401


async def test_stream_flag_ignored(client, demo_api_key):
    reqs = items(1)
    reqs[0]["body"]["stream"] = True
    r = await client.post("/v1/batch/chat", json={"requests": reqs}, headers=hdr(demo_api_key))
    assert r.json()["results"][0]["status"] == "success"


async def test_deadline_skip(settings):
    s = settings.model_copy(update={"request_deadline_s": 0.5})
    async with build_app(s) as (app, client, _store):
        adapter = mock_adapter(app)
        orig = adapter.chat

        async def slow(preq):
            await asyncio.sleep(0.2)
            return await orig(preq)
        adapter.chat = slow
        r = await client.post("/v1/batch/chat", json={"requests": items(6), "concurrency": 1},
                              headers=hdr(s.demo_api_key))
        assert r.status_code == 200, r.text
        st = [x["status"] for x in r.json()["results"]]
        assert st[0] == "success" and st[-1] == "skipped_deadline"
        assert "skipped_deadline" in st and r.json()["totals"]["skipped"] >= 1
        # skipped items are never a prefix gap: once skipped, all later ones are skipped
        first = st.index("skipped_deadline")
        assert all(x == "skipped_deadline" for x in st[first:])


# ---- jobs -------------------------------------------------------------------------------
async def test_job_slicing(client, demo_api_key):
    h = hdr(demo_api_key)
    r = await client.post("/v1/batch/jobs", json={"requests": items(5), "concurrency": 1},
                          headers=h)
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["id"].startswith("job_") and job["total"] == 5 and job["status"] == "pending"
    jid = job["id"]
    r = await client.get(f"/v1/batch/jobs/{jid}", headers=h)
    assert r.json()["counts"]["pending"] == 5 and r.json()["results"][0]["status"] == "pending"
    r = await client.post(f"/v1/batch/jobs/{jid}/run?limit=2", headers=h)
    j = r.json()
    assert j["processed"] == 2 and j["counts"]["succeeded"] == 2 and j["counts"]["pending"] == 3
    assert j["status"] == "running"
    r = await client.post(f"/v1/batch/jobs/{jid}/run?limit=10", headers=h)
    j = r.json()
    assert j["processed"] == 3 and j["status"] == "completed" and j["counts"]["succeeded"] == 5
    assert j["totals"]["total_tokens"] > 0
    r = await client.post(f"/v1/batch/jobs/{jid}/run", headers=h)
    assert r.json()["processed"] == 0
    r = await client.get(f"/v1/batch/jobs/{jid}", headers=h)
    res = r.json()["results"]
    assert [x["custom_id"] for x in res] == [f"item-{i}" for i in range(5)]
    assert res[3]["response"]["choices"][0]["message"]["content"] == "Echo: text 3"
    r = await client.get(f"/v1/batch/jobs/{jid}?results=false", headers=h)
    assert "results" not in r.json()


async def test_job_failure_and_stop_on_error(client, demo_api_key):
    h = hdr(demo_api_key)
    reqs = items(4)
    reqs[1]["body"]["model"] = "nope"
    jid = (await client.post("/v1/batch/jobs", json={"requests": reqs, "concurrency": 1,
                                                     "stop_on_error": True},
                             headers=h)).json()["id"]
    j = (await client.post(f"/v1/batch/jobs/{jid}/run?limit=10", headers=h)).json()
    assert j["status"] == "completed"
    assert j["counts"] == {"pending": 0, "running": 0, "succeeded": 1, "failed": 1,
                           "skipped": 2}
    res = (await client.get(f"/v1/batch/jobs/{jid}", headers=h)).json()["results"]
    assert res[1]["error"]["code"] == "model_not_found"


async def test_job_tenant_isolation(client, demo_api_key, other_key):
    jid = (await client.post("/v1/batch/jobs", json={"requests": items(2)},
                             headers=hdr(demo_api_key))).json()["id"]
    for method, path in (("GET", f"/v1/batch/jobs/{jid}"),
                         ("POST", f"/v1/batch/jobs/{jid}/run")):
        r = await client.request(method, path, headers=hdr(other_key))
        assert r.status_code == 404, (method, r.text)
    r = await client.get(f"/v1/batch/jobs/{jid}", headers=hdr(demo_api_key))
    assert r.status_code == 200
    r = await client.get("/v1/batch/jobs/job_missing", headers=hdr(demo_api_key))
    assert r.status_code == 404


async def test_job_persists_redacted_bodies(client, store, demo_api_key):
    h = hdr(demo_api_key)
    reqs = [{"custom_id": "p", "body": body("mock-echo", "mail bob@example.com")}]
    jid = (await client.post("/v1/batch/jobs", json={"requests": reqs}, headers=h)).json()["id"]
    async with store.engine.connect() as conn:
        stored = (await conn.execute(sa.select(batch_job_items.c.body))).scalars().all()
    assert "bob@example.com" not in str(stored) and "[EMAIL_1]" in str(stored)
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="block"))
    r = await client.post("/v1/batch/jobs", json={"requests": reqs}, headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == "pii_blocked"
    _ = jid


async def test_concurrent_runs_do_not_double_process(client, app, demo_api_key):
    h = hdr(demo_api_key)
    jid = (await client.post("/v1/batch/jobs", json={"requests": items(6), "concurrency": 1},
                             headers=h)).json()["id"]
    calls = []
    adapter = mock_adapter(app)
    orig = adapter.chat

    async def spy(preq):
        calls.append(preq.messages[-1].content)
        return await orig(preq)
    adapter.chat = spy
    await asyncio.gather(*[client.post(f"/v1/batch/jobs/{jid}/run?limit=6", headers=h)
                           for _ in range(2)])
    assert sorted(calls) == sorted(f"text {i}" for i in range(6))
    j = (await client.get(f"/v1/batch/jobs/{jid}?results=false", headers=h)).json()
    assert j["status"] == "completed" and j["counts"]["succeeded"] == 6


async def test_job_limit_validation(client, demo_api_key):
    h = hdr(demo_api_key)
    jid = (await client.post("/v1/batch/jobs", json={"requests": items(1)},
                             headers=h)).json()["id"]
    r = await client.post(f"/v1/batch/jobs/{jid}/run?limit=0", headers=h)
    assert r.status_code == 400
    r = await client.post("/v1/batch/jobs", json={"requests": items(501)}, headers=h)
    assert r.status_code == 400


_ = pytest
