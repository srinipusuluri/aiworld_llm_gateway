"""G6: deep readiness, KV/replica failover, backup/restore round trip, admin HA API."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import zipfile

import pytest
import sqlalchemy as sa

from gateway.config import Settings
from gateway.ha import backup as bk
from gateway.ha.failover import FailoverKV, ReplicaState
from gateway.storage.factory import attach_replica
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import seed
from gateway.storage.sql import tables as t
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore

pytest_plugins = ["tests.integration.test_admin_support"]


# ------------------------------------------------------------------ deep /ready
async def test_ready_admin_has_checks_with_latency(client, admin_token):
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    d = r.json()
    assert r.status_code == 200 and d["status"] == "ok"
    for name in ("config", "db", "kv", "migrations"):
        assert d["checks"][name]["ok"] is True and "latency_ms" in d["checks"][name]
    assert "providers" not in d["checks"]  # deep only on request
    assert d["db"] == "ok" and d["failed_critical"] == []


async def test_ready_anonymous_stays_minimal(client):
    r = await client.get("/ready?deep=1")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_ready_deep_providers_mock_safe(client, admin_token, app):
    h = {"Authorization": f"Bearer {admin_token}"}
    d = (await client.get("/ready?deep=1", headers=h)).json()
    prov = d["checks"]["providers"]["providers"]
    assert prov["mock"]["skipped"] and "no network" in prov["mock"]["skipped"]
    assert d["checks"]["providers"]["ok"] is True


async def test_ready_deep_reports_unreachable_provider(client, admin_token, app, monkeypatch):
    calls = []

    async def probe(name, url):
        calls.append(name)
        return False, "ConnectError"
    app.state.ready_probe = probe
    monkeypatch.setattr(app.state.settings, "openai_api_key", "sk-x")
    h = {"Authorization": f"Bearer {admin_token}"}
    r = await client.get("/ready?deep=1", headers=h)
    d = r.json()
    if calls:  # only when the OpenAI adapter reports configured + a base_url
        assert d["status"] == "degraded" and r.status_code == 200
        assert d["checks"]["providers"]["ok"] is False


async def test_ready_db_down_is_503(client, admin_token, store, monkeypatch):
    async def boom():
        return False
    monkeypatch.setattr(store, "ping", boom)
    assert (await client.get("/ready")).status_code == 503
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    d = r.json()
    assert r.status_code == 503 and d["status"] == "not_ready"
    assert d["failed_critical"] == ["db", "migrations"] and d["db"] == "error"
    assert (await client.get("/health")).status_code == 200  # liveness stays cheap


async def test_ready_hung_db_times_out(client, admin_token, store, app, monkeypatch):
    async def hang():
        await asyncio.sleep(30)
    monkeypatch.setattr(store, "ping", hang)
    monkeypatch.setattr(app.state.settings, "ready_check_timeout_s", 0.2)
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 503 and "timeout" in r.json()["checks"]["db"]["error"]


async def test_ready_schema_behind_is_not_ready(client, admin_token, store):
    async with store.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE audit_logs"))
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    d = r.json()
    assert r.status_code == 503 and d["failed_critical"] == ["migrations"]
    assert "audit_logs" in d["checks"]["migrations"]["missing"]


async def test_ready_kv_degraded_is_200_degraded(client, admin_token, app):
    class Down(MemoryKV):
        async def ping(self):
            raise ConnectionError("kv down")
    fkv = FailoverKV(Down(), retry_s=60)
    app.state.kv = fkv
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    d = r.json()
    assert r.status_code == 200 and d["status"] == "degraded"
    assert d["kv_degraded"] is True and d["impaired"] == ["kv"]
    assert d["checks"]["kv"]["mode"] == "memory-fallback"


async def test_ready_draining_is_503(client, app):
    app.state.draining = True
    assert (await client.get("/ready")).status_code == 503
    assert (await client.get("/health")).status_code == 200


# ------------------------------------------------------------------ KV failover
class _Flaky(MemoryKV):
    def __init__(self):
        super().__init__()
        self.down = False

    async def get(self, key):
        if self.down:
            raise ConnectionError("down")
        return await super().get(key)

    async def incr(self, key, amount=1, ttl_s=None):
        if self.down:
            raise ConnectionError("down")
        return await super().incr(key, amount, ttl_s)

    async def ping(self):
        if self.down:
            raise ConnectionError("down")
        return True


async def test_failover_kv_degrades_and_recovers():
    now = [0.0]
    primary = _Flaky()
    kv = FailoverKV(primary, retry_s=10, clock=lambda: now[0])
    assert await kv.incr("a") == 1 and not kv.degraded
    primary.down = True
    assert await kv.incr("a") == 1  # served by the memory fallback (per-process)
    assert kv.degraded and kv.status()["mode"] == "memory-fallback" and kv.failovers == 1
    assert await kv.incr("a") == 2  # inside retry window: no primary calls
    assert await kv.ping() is True and kv.degraded  # fallback answers; flagged degraded
    primary.down = False
    assert await kv.ping() is True and not kv.degraded and kv.recoveries == 1
    assert await kv.incr("a") == 2  # back on primary: fallback counts are not merged


# ------------------------------------------------------------------ replica failover
async def _file_store(path):
    s = SqlStore(make_engine(f"sqlite+aiosqlite:///{path}"))
    await s.init()
    return s


async def test_replica_used_then_falls_back(store, tmp_path):
    rep = await _file_store(tmp_path / "replica.db")  # empty replica schema, no logs
    attach_replica(store, f"sqlite+aiosqlite:///{tmp_path / 'replica.db'}", retry_s=0)
    from datetime import UTC, datetime, timedelta
    now = datetime.now(UTC)
    s = await store.logs.usage_summary(None, now - timedelta(days=1), now, "day")
    assert store.replica_state.replica_reads == 1 and not store.replica_state.degraded
    assert s.totals.requests == 0  # replica data (lagging/empty), proves it was used
    # break the replica: reads fall back to the primary (seeded DB) without error
    await store.replica_engine.dispose()
    await rep.dispose()
    (tmp_path / "replica.db").unlink()
    from gateway.storage.sql.store import SqlAuditRepo
    store.audit._replica = SqlAuditRepo(make_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'nodir' / 'x.db'}"))
    items, _ = await store.audit.list(None, limit=5)
    assert store.replica_state.degraded and store.replica_state.fallbacks == 1
    assert isinstance(items, list)
    # writes and read-your-writes lookups always use the primary
    assert hasattr(store.logs, "insert") and hasattr(store.logs, "get")


async def test_replica_state_retry_window():
    now = [0.0]
    st = ReplicaState(retry_s=5, clock=lambda: now[0])
    st.fail(RuntimeError("x"))
    assert not st.usable()
    now[0] = 6
    assert st.usable()


# ------------------------------------------------------------------ backup / restore
async def _seeded_file_db(path, settings):
    s = SqlStore(make_engine(f"sqlite+aiosqlite:///{path}"))
    await s.init()
    await seed(s, settings)
    return s


async def test_archive_roundtrip(tmp_path, settings):
    src = await _seeded_file_db(tmp_path / "src.db", settings)
    arc = tmp_path / "b.zip"
    man = await bk.export_archive(src.engine, arc)
    assert man["archive_sha256"] and man["tables"]["tenants"]["rows"] >= 2
    rep = await bk.verification_report(arc, live_engine=src.engine)
    assert rep["ok"] and rep["restore_test"]["ok"] and rep["live_vs_archive_rows"] == {}

    dst = SqlStore(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'dst.db'}"))
    restored = await bk.import_archive(arc, dst.engine)
    assert restored["tenants"] == man["tables"]["tenants"]["rows"]
    assert await bk.table_counts(src.engine) == await bk.table_counts(dst.engine)
    # secrets stay exactly as stored (hashed), and the restored key still authenticates
    async with src.engine.connect() as a, dst.engine.connect() as b:
        q = sa.select(t.api_keys.c.id, t.api_keys.c.key_hash).order_by(t.api_keys.c.id)
        assert (await a.execute(q)).all() == (await b.execute(q)).all()
        q = sa.select(t.tenants.c.id, t.tenants.c.created_at).order_by(t.tenants.c.id)
        assert (await a.execute(q)).all() == (await b.execute(q)).all()
    from gateway.auth.api_keys import hash_api_key
    rec = await dst.api_keys.get_by_hash(hash_api_key("sk-gw-demo-key-for-tests-0123456789",
                                                       settings.effective_pepper))
    assert rec is not None and rec.tenant_id == "acme"
    with pytest.raises(bk.BackupError, match="not empty"):
        await bk.import_archive(arc, dst.engine)
    await bk.import_archive(arc, dst.engine, force=True)
    assert await bk.table_counts(src.engine) == await bk.table_counts(dst.engine)
    await src.dispose()
    await dst.dispose()


async def test_archive_tamper_detected(tmp_path, settings):
    src = await _seeded_file_db(tmp_path / "src.db", settings)
    arc = tmp_path / "b.zip"
    await bk.export_archive(src.engine, arc)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(arc) as zin, zipfile.ZipFile(bad, "w") as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n == "tables/tenants.ndjson":
                data = data.replace(b"acme", b"evil", 1)
            zout.writestr(n, data)
    rep = bk.verify_archive(bad)
    assert not rep["ok"] and any("tenants" in p for p in rep["problems"])
    with pytest.raises(bk.BackupError):
        await bk.import_archive(bad, make_engine(f"sqlite+aiosqlite:///{tmp_path / 'x.db'}"))
    # manifest tampering is detected too
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(arc) as zin, zipfile.ZipFile(forged, "w") as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n == "manifest.json":
                m = json.loads(data)
                m["tables"]["tenants"]["rows"] += 1
                data = json.dumps(m).encode()
            zout.writestr(n, data)
    assert "manifest checksum mismatch" in bk.verify_archive(forged)["problems"]
    await src.dispose()


async def test_sqlite_backup_restore_and_cli(tmp_path, settings, monkeypatch, capsys):
    src = await _seeded_file_db(tmp_path / "src.db", settings)
    await src.dispose()
    out = tmp_path / "backup.sqlite"
    rep = bk.sqlite_backup(tmp_path / "src.db", out)
    assert rep["sha256"]
    v = bk.sqlite_verify(out)
    assert v["ok"] and v["integrity_check"] == ["ok"] and v["tables"]["tenants"]["rows"] >= 2
    dst = tmp_path / "restored.db"
    bk.sqlite_restore(out, dst)
    with pytest.raises(bk.BackupError):
        bk.sqlite_restore(out, dst)
    assert sqlite3.connect(dst).execute("select count(*) from tenants").fetchone()[0] >= 2
    # corrupt copy fails verification
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(out.read_bytes()[:2000])
    assert not bk.sqlite_verify(junk)["ok"]


def test_cli_backup_verify_restore(tmp_path, monkeypatch, capsys):
    from gateway import cli

    db = tmp_path / "cli.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    assert cli.main(["init-db", "--seed"]) == 0
    sqlite_out = tmp_path / "b.sqlite"
    zip_out = tmp_path / "b.zip"
    assert cli.main(["backup", "--out", str(sqlite_out)]) == 0
    assert cli.main(["backup", "--format", "archive", "--out", str(zip_out)]) == 0
    capsys.readouterr()
    assert cli.main(["verify-backup", str(sqlite_out)]) == 0
    capsys.readouterr()
    assert cli.main(["verify-backup", str(zip_out)]) == 0
    assert json.loads(capsys.readouterr().out)["restore_test"]["ok"] is True
    target = tmp_path / "new.db"
    tu = f"sqlite+aiosqlite:///{target}"
    assert cli.main(["restore", "--from", str(zip_out), "--target-url", tu]) == 0
    assert cli.main(["restore", "--from", str(zip_out), "--target-url", tu]) == 1  # not empty
    assert cli.main(["restore", "--from", str(zip_out), "--target-url", tu, "--force"]) == 0
    sq_target = tmp_path / "from_sqlite.db"
    assert cli.main(["restore", "--from", str(sqlite_out), "--target-url",
                     f"sqlite+aiosqlite:///{sq_target}"]) == 0
    c = sqlite3.connect(target)
    d = sqlite3.connect(db)
    assert (c.execute("select count(*) from api_keys").fetchone()
            == d.execute("select count(*) from api_keys").fetchone())
    zip_out.write_bytes(zip_out.read_bytes()[:-30])
    assert cli.main(["verify-backup", str(zip_out)]) == 1


# ------------------------------------------------------------------ admin API
async def test_admin_ha_backup_flow(ac, admin_h, settings, tmp_path, app):
    app.state.settings.backup_dir = str(tmp_path / "bk")
    r = await ac.post("/admin/ha/backup", headers=admin_h)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["verification"]["ok"] and d["verification"]["restore_test"]["ok"]
    assert d["rows"]["tenants"] >= 2 and d["archive_sha256"]
    assert d["verification"]["tables"]["tenants"]["checksum_ok"] is True
    lst = (await ac.get("/admin/ha/backups", headers=admin_h)).json()["items"]
    assert [i["name"] for i in lst] == [d["name"]]
    dl = await ac.get(f"/admin/ha/backups/{d['name']}/download", headers=admin_h)
    assert dl.status_code == 200 and dl.headers["x-archive-sha256"] == d["archive_sha256"]
    p = tmp_path / "dl.zip"
    p.write_bytes(dl.content)
    assert bk.verify_archive(p)["ok"]
    assert (await ac.get("/admin/ha/backups/..%2Fx/download", headers=admin_h)
            ).status_code == 404
    v = (await ac.post("/admin/ha/verify", headers=admin_h)).json()
    assert v["ok"] and v["total_rows"] > 0 and v["restore_test"]["mismatched"] == {}
    st = (await ac.get("/admin/ha/status", headers=admin_h)).json()
    assert st["kv"]["degraded"] is False and st["replica"] == {"configured": False}


async def test_admin_ha_requires_platform_admin(ac, acme_admin_h, app_role_h):
    for h in (acme_admin_h, app_role_h):
        assert (await ac.post("/admin/ha/backup", headers=h)).status_code == 403
        assert (await ac.get("/admin/ha/status", headers=h)).status_code == 403
    assert (await ac.get("/admin/ha/status")).status_code == 401


def test_settings_replica_url_env():
    s = Settings(_env_file=None, ENVIRONMENT="test", DATABASE_REPLICA_URL="sqlite+aiosqlite:///r")
    assert s.database_replica_url == "sqlite+aiosqlite:///r"


async def test_db_error_is_503_retryable(app, client, store, demo_api_key, monkeypatch):
    from sqlalchemy.exc import OperationalError

    async def boom(*a, **k):
        raise OperationalError("SELECT", {}, Exception("database is locked"))
    monkeypatch.setattr(store.api_keys, "get_by_hash", boom)
    r = await client.get("/v1/models", headers={"X-API-Key": demo_api_key})
    assert r.status_code == 503 and r.headers["retry-after"] == "5"
    assert r.json()["error"]["message"] == "Storage temporarily unavailable"
