"""UC69 replica/dependency failover drill and UC70 backup, restore and verification (G6)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .common import Env, Skip, T, scenario

ROOT = Path(__file__).resolve().parents[2]
GATEWAY_DIR = ROOT / "apps" / "gateway"


@scenario("UC69")
def uc69(env: Env, t: T):
    t.sent("GET /ready (anonymous and admin, ?deep=1), GET /admin/ha/status; then run "
           "scripts/failover_drill.py (own port, temp DBs, fake KV) and read its report")
    t.expected("deep /ready lists every dependency with latency; anonymous sees status only; the "
               "drill shows KV fail-open (degraded), primary DB fail-closed (503, no data loss), "
               "replica fail-open to primary, and in-flight request surviving SIGTERM")
    anon = env.http.get("/ready")
    t.check("anonymous /ready is minimal (status only)", anon.status_code == 200
            and set(anon.json()) == {"status"}, anon.json())
    r = env.admin("GET", "/ready?deep=1")
    if r.status == 404 or "checks" not in r.json:
        raise Skip("this gateway does not expose deep /ready (G6 not deployed)")
    chk = r.json["checks"]
    t.check("db, kv, config, migrations each report ok + latency_ms",
            all(chk[k]["ok"] and "latency_ms" in chk[k] for k in ("db", "kv", "config", "migrations")),
            {k: (v["ok"], v["latency_ms"]) for k, v in chk.items()})
    t.check("deep=1 adds a provider check that does not call the mock over the network",
            "providers" in chk and "no network" in chk["providers"]["providers"]["mock"]["skipped"],
            chk.get("providers", {}).get("providers", {}).get("mock"))
    t.check("status is ok or degraded (never silently 5xx) with an explicit http code",
            r.status == 200 and r.json["status"] in ("ok", "degraded"), r.json["status"])
    st = env.admin("GET", "/admin/ha/status")
    t.check("/admin/ha/status exposes KV and replica failover state",
            st.status == 200 and "kv" in st.json and "replica" in st.json, st.json)
    sb = env.sandbox(t, "UC69")
    t.defer(lambda: env.revoke(sb.key_id))
    t.check("tenant-role key cannot read /admin/ha/status",
            env.as_key(sb.key, "GET", "/admin/ha/status").status == 403)

    with tempfile.NamedTemporaryFile(suffix=".json") as tf:
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "failover_drill.py"),
                            "--port", "8871", "--json", tf.name],
                           capture_output=True, text=True, timeout=300)
        try:
            rep = json.loads(Path(tf.name).read_text())
        except Exception:  # noqa: BLE001
            raise AssertionError(f"drill produced no report: {p.stderr[-300:]}") from None
    sc = rep["scenarios"]
    t.ev("drill caveat", rep["caveat"])
    t.check("baseline: /health, /ready ok, chat 200", sc["baseline"]["ok"], sc["baseline"]["ready_status"])
    kv = sc["kv_outage"]
    t.check("KV outage fails OPEN: chat keeps returning 200, /ready degraded then ok after restart",
            kv["ok"], {"during": kv["ready_during"]["status"], "chat": kv["next_5_statuses"],
                       "recover_s": kv["seconds_until_ready_ok_after_kv_restart"]})
    db = sc["primary_db_outage"]
    t.check("primary DB outage fails CLOSED: /health 200, /ready 503, chat not served, recovers",
            db["ok"], {"ready": db["ready"]["http"], "chat": db["chat_with_api_key"]["status"],
                       "recover_s": db["seconds_until_ready_200_after_unlock"]})
    t.check("admin analytics still served from the replica during the primary outage",
            db["admin_usage_summary_from_replica"]["status"] == 200,
            db["admin_usage_summary_from_replica"])
    rp = sc["replica_outage"]
    t.check("replica outage falls back to primary (200) and /ready flags degraded", rp["ok"],
            {"first_read_s": rp["first_admin_read"]["seconds"], "ready": rp["ready_during"]})
    gs = sc["graceful_shutdown"]
    t.check("SIGTERM: in-flight request finished (not dropped) and process exited cleanly",
            gs["ok"], {"in_flight": gs["in_flight_request"], "exit": gs["process_exit_code"]})
    t.ev("measured (local, SQLite, loopback)", {
        "kv_detect_s": kv["seconds_until_ready_reports_degraded"],
        "kv_recover_s": kv["seconds_until_ready_ok_after_kv_restart"],
        "db_ready_503_after_s": db["seconds_to_detect_not_ready"],
        "db_recover_s": db["seconds_until_ready_200_after_unlock"],
        "replica_first_fallback_read_s": rp["first_admin_read"]["seconds"],
        "sigterm_to_exit_s": gs["seconds_sigterm_to_exit"]})
    t.ev("full_report", rep)


@scenario("UC70")
def uc70(env: Env, t: T):
    t.sent("POST /admin/ha/backup, download the archive, tamper a copy, POST /admin/ha/verify, "
           "restore the archive into a throwaway SQLite DB with the CLI and compare row counts")
    t.expected("archive has per-table row counts + SHA-256; tampering is detected; restore "
               "reproduces every table's row count; secrets stay hashed; verification report ok")
    r = env.admin("POST", "/admin/ha/backup")
    if r.status == 404:
        raise Skip("this gateway does not expose /admin/ha/backup (G6 not deployed)")
    t.check("backup created (201) with checksum and verification ok",
            r.status == 201 and r.json["verification"]["ok"] and len(r.json["archive_sha256"]) == 64,
            r.json.get("verification", {}).get("restore_test"))
    b = r.json
    t.ev("rows", b["rows"])
    t.check("every table has a row count and a checksum_ok flag",
            all(v["checksum_ok"] for v in b["verification"]["tables"].values()),
            len(b["verification"]["tables"]))
    dl = env.admin("GET", f"/admin/ha/backups/{b['name']}/download")
    t.check("download matches the reported SHA-256",
            dl.status == 200 and hashlib.sha256(dl.r.content).hexdigest() == b["archive_sha256"]
            and dl.h["x-archive-sha256"] == b["archive_sha256"], dl.h.get("x-archive-sha256"))
    with tempfile.TemporaryDirectory(prefix="uc70-") as d:
        arc = Path(d) / "backup.zip"
        arc.write_bytes(dl.r.content)
        with zipfile.ZipFile(arc) as z:
            manifest = json.loads(z.read("manifest.json"))
            t.check("manifest lists per-table rows + sha256 and a manifest checksum",
                    manifest["format"].startswith("llm-gateway-archive")
                    and all("sha256" in m for m in manifest["tables"].values())
                    and manifest.get("manifest_sha256"), manifest["dialect"])
            keys = z.read("tables/api_keys.ndjson").decode()
            t.check("secrets are exported as stored (hashes only, no sk-gw- plaintext)",
                    "key_hash" in keys and not re.search(r"sk-gw-[A-Za-z0-9_-]{24,}", keys),
                    "api_keys: key_hash + 12-char prefix only")
            bad = Path(d) / "tampered.zip"
            with zipfile.ZipFile(bad, "w") as zo:
                for n in z.namelist():
                    data = z.read(n)
                    if n == "tables/tenants.ndjson":
                        data = data[:-3] + b"X\n\n"
                    zo.writestr(n, data)
        with zipfile.ZipFile(bad) as z:
            ok_tbl = hashlib.sha256(z.read("tables/tenants.ndjson")).hexdigest() \
                == manifest["tables"]["tenants"]["sha256"]
        t.check("a tampered copy no longer matches its manifest checksum", not ok_tbl)
        target = Path(d) / "restored.db"
        py = str(GATEWAY_DIR / ".venv" / "bin" / "python")
        py = py if Path(py).exists() else sys.executable
        cli = subprocess.run([py, "-m", "gateway.cli", "restore", "--from", str(arc),
                              "--target-url", f"sqlite+aiosqlite:///{target}"],
                             cwd=GATEWAY_DIR, capture_output=True, text=True, timeout=120)
        t.check("`gateway restore` into a fresh DB succeeds", cli.returncode == 0, cli.stderr[-200:])
        if cli.returncode == 0:
            c = sqlite3.connect(target)
            mism = {n: (c.execute(f'select count(*) from "{n}"').fetchone()[0], m["rows"])
                    for n, m in manifest["tables"].items()
                    if c.execute(f'select count(*) from "{n}"').fetchone()[0] != m["rows"]}
            t.check("restored row counts equal the manifest for all tables", not mism, mism or
                    f"{len(manifest['tables'])} tables match")
            again = subprocess.run([py, "-m", "gateway.cli", "restore", "--from", str(arc),
                                    "--target-url", f"sqlite+aiosqlite:///{target}"],
                                   cwd=GATEWAY_DIR, capture_output=True, text=True, timeout=120)
            t.check("restoring over a non-empty DB is refused without --force",
                    again.returncode == 1 and "not empty" in again.stderr, again.stderr.strip()[-80:])
        ver = subprocess.run([py, "-m", "gateway.cli", "verify-backup", str(arc)], cwd=GATEWAY_DIR,
                             capture_output=True, text=True, timeout=120)
        t.check("`gateway verify-backup` passes on the archive", ver.returncode == 0, ver.stderr[-100:])
    v = env.admin("POST", "/admin/ha/verify")
    t.check("live verification report: archive ok + temp-DB restore test ok",
            v.status == 200 and v.json["ok"] and v.json["restore_test"]["ok"],
            {"rows": v.json.get("total_rows"), "restore": v.json.get("restore_test")})
    sb = env.sandbox(t, "UC70")
    t.defer(lambda: env.revoke(sb.key_id))
    t.check("tenant admin keys cannot create or download backups",
            env.as_key(sb.key, "POST", "/admin/ha/backup").status == 403)
