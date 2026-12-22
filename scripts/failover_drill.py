#!/usr/bin/env python
"""UC69 failover drill: simulate KV / primary DB / replica outages against a LOCAL gateway.

Starts its own gateway (own port, temp SQLite DBs, a fake Upstash-compatible KV server) and
injects faults, then reports what failed OPEN (kept serving) and what failed CLOSED (refused),
with the timings it observed on THIS machine. It never touches any other gateway.

  apps/gateway/.venv/bin/python scripts/failover_drill.py [--port 8871] [--json out.json]

How faults are injected (and what that does NOT prove):
  * KV outage        : the fake Upstash REST server is stopped, then restarted.
  * primary DB outage: an EXCLUSIVE lock held on the SQLite file by the drill (every other
                       connection blocks, then fails after SQLite's 5 s busy timeout).
  * replica outage   : same lock on the replica file. The "replica" is a snapshot copy made with
                       the sqlite backup API; it is NOT streaming replication.
  * shutdown         : SIGTERM sent while a slow request is in flight.
SQLite lock timing, a loopback network and a single process say nothing about Postgres/Neon
failover, cross-AZ latency or multi-replica behaviour. Treat numbers as local measurements only.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
GW = ROOT / "apps" / "gateway"
ADMIN_USER, ADMIN_PW = "drill-admin", "drill-admin-pass-0001"
DEMO_KEY = "sk-gw-drill-demo-key-0001"
KV_RETRY_S = 3


# --------------------------------------------------------------------------- fake Upstash
class FakeUpstash:
    """Minimal Upstash REST-compatible KV (PING GET SET[NX,EX] INCRBY EXPIRE DEL)."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.data: dict[str, str] = {}
        self.server: ThreadingHTTPServer | None = None
        self.requests = 0

    def _cmd(self, args: list[str]):
        op = args[0].upper()
        if op == "PING":
            return "PONG"
        if op == "GET":
            return self.data.get(args[1])
        if op == "SET":
            if "NX" in [a.upper() for a in args[3:]] and args[1] in self.data:
                return None
            self.data[args[1]] = args[2]
            return "OK"
        if op == "INCRBY":
            self.data[args[1]] = str(int(self.data.get(args[1], "0")) + int(args[2]))
            return int(self.data[args[1]])
        if op == "EXPIRE":
            return 1
        if op == "DEL":
            return 1 if self.data.pop(args[1], None) is not None else 0
        raise ValueError(f"unsupported {op}")

    def start(self) -> None:
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_POST(self):  # noqa: N802
                fake.requests += 1
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
                try:
                    if self.path.rstrip("/").endswith("pipeline"):
                        out: object = [{"result": fake._cmd(c)} for c in body]
                    else:
                        out = {"result": fake._cmd(body)}
                    code = 200
                except Exception as exc:  # noqa: BLE001
                    out, code = {"error": str(exc)}, 400
                raw = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        ThreadingHTTPServer.allow_reuse_address = True
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


# --------------------------------------------------------------------------- helpers
def free_port(preferred: int) -> int:
    for p in [preferred, *range(preferred + 1, preferred + 40)]:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise RuntimeError("no free port")


class DbLock:
    """Hold an EXCLUSIVE lock on a SQLite file (blocks all other connections)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn: sqlite3.Connection | None = None

    def acquire(self) -> None:
        self.conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=10)
        self.conn.execute("BEGIN EXCLUSIVE")

    def release(self) -> None:
        if self.conn:
            try:
                self.conn.execute("ROLLBACK")
            finally:
                self.conn.close()
                self.conn = None


def timed(client: httpx.Client, method: str, url: str, **kw) -> tuple[int | str, float, dict]:
    t0 = time.perf_counter()
    try:
        r = client.request(method, url, **kw)
        try:
            body = r.json()
        except Exception:  # noqa: BLE001
            body = {}
        return r.status_code, round(time.perf_counter() - t0, 2), body
    except Exception as exc:  # noqa: BLE001
        return f"conn:{type(exc).__name__}", round(time.perf_counter() - t0, 2), {}


def wait_until(fn, timeout: float, every: float = 0.25):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        v = fn()
        if v:
            return round(time.perf_counter() - t0, 2)
        time.sleep(every)
    return None


class Drill:
    def __init__(self, port: int, workdir: Path) -> None:
        self.port = port
        self.dir = workdir
        self.base = f"http://127.0.0.1:{port}"
        self.primary = workdir / "primary.db"
        self.replica = workdir / "replica.db"
        self.kv_port = free_port(port + 100)
        self.kv = FakeUpstash(self.kv_port)
        self.proc: subprocess.Popen | None = None
        self.http = httpx.Client(base_url=self.base, timeout=30,
                                 headers={"Connection": "close"})  # no stale keep-alive
        self.token = ""
        self.results: dict[str, dict] = {}

    # ---- environment
    def env(self) -> dict[str, str]:
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("DATABASE_", "UPSTASH", "KV_", "VERCEL"))}
        e.update(
            ENVIRONMENT="development", LOG_LEVEL="WARNING",
            DATABASE_URL=f"sqlite+aiosqlite:///{self.primary}",
            DATABASE_REPLICA_URL=f"sqlite+aiosqlite:///{self.replica}",
            REPLICA_RETRY_S="3", KV_RETRY_S=str(KV_RETRY_S), READY_CHECK_TIMEOUT_S="2",
            UPSTASH_REDIS_REST_URL=f"http://127.0.0.1:{self.kv_port}",
            UPSTASH_REDIS_REST_TOKEN="drill-token",
            ADMIN_USERNAME=ADMIN_USER, ADMIN_PASSWORD=ADMIN_PW, DEMO_API_KEY=DEMO_KEY,
            PROVIDER_TIMEOUT_S="3", REQUEST_DEADLINE_S="20", SEED_DEMO_DATA="true",
            AUTO_MIGRATE="true")
        return e

    def prepare_dbs(self) -> None:
        env = self.env()
        subprocess.run([sys.executable, "-m", "gateway.cli", "init-db", "--seed"], cwd=GW,
                       env=env, check=True, capture_output=True)
        sys.path.insert(0, str(GW))
        from gateway.ha.backup import sqlite_backup  # noqa: PLC0415
        sqlite_backup(self.primary, self.replica)

    def start_gateway(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "gateway.main:app", "--host", "127.0.0.1",
             "--port", str(self.port), "--timeout-graceful-shutdown", "15"],
            cwd=GW, env=self.env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        ok = wait_until(lambda: timed(self.http, "GET", "/health")[0] == 200, 40)
        if ok is None:
            raise RuntimeError("gateway did not start")
        self.token = self.http.post("/auth/token", json={
            "username": ADMIN_USER, "password": ADMIN_PW}).json()["access_token"]

    def stop_gateway(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    # ---- calls
    @property
    def admin_h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def ready(self) -> tuple[int | str, float, dict]:
        return timed(self.http, "GET", "/ready", headers=self.admin_h)

    def chat(self, text: str = "drill ping") -> tuple[int | str, float, dict]:
        return timed(self.http, "POST", "/v1/chat/completions", headers={"X-API-Key": DEMO_KEY},
                     json={"model": "mock-echo", "messages": [{"role": "user", "content": text}]})

    def usage(self) -> tuple[int | str, float, dict]:
        return timed(self.http, "GET", "/admin/usage/summary?group_by=day", headers=self.admin_h)

    def snap(self) -> dict:
        _, _, rd = self.ready()
        checks = rd.get("checks", {})
        return {"status": rd.get("status"), "impaired": rd.get("impaired"),
                "failed_critical": rd.get("failed_critical"),
                "kv_mode": checks.get("kv", {}).get("mode"),
                "replica_degraded": (checks.get("replica", {}).get("state") or {}
                                     ).get("degraded")}

    # ---- scenarios
    def s0_baseline(self) -> dict:
        h = timed(self.http, "GET", "/health")
        r = self.ready()
        c = self.chat("baseline")
        u = self.usage()
        out = {"health": h[0], "ready": r[0], "ready_status": r[2].get("status"),
               "ready_checks": {k: {"ok": v.get("ok"), "latency_ms": v.get("latency_ms")}
                                for k, v in r[2].get("checks", {}).items()},
               "chat": c[0], "chat_s": c[1], "admin_usage": u[0], "kv_requests": self.kv.requests}
        out["ok"] = (h[0] == 200 and r[0] == 200 and r[2].get("status") == "ok"
                     and c[0] == 200 and u[0] == 200)
        return out

    def s1_kv_outage(self) -> dict:
        self.kv.stop()
        t0 = time.perf_counter()
        first = self.chat("kv down first")
        statuses = [self.chat(f"kv down {i}")[0] for i in range(5)]
        detect = wait_until(lambda: self.ready()[2].get("status") == "degraded", 10)
        during = self.snap()
        rl_hdr = self.http.post("/v1/chat/completions", headers={"X-API-Key": DEMO_KEY}, json={
            "model": "mock-echo", "messages": [{"role": "user", "content": "hdr"}]}
        ).headers.get("x-ratelimit-remaining")
        self.kv.start()
        recover = wait_until(lambda: self.ready()[2].get("status") == "ok", 30, 0.5)
        after = self.snap()
        return {
            "first_request_during_outage": {"status": first[0], "seconds": first[1]},
            "next_5_statuses": statuses,
            "seconds_until_ready_reports_degraded": detect,
            "ready_during": during, "ratelimit_remaining_header_during": rl_hdr,
            "seconds_until_ready_ok_after_kv_restart": recover, "ready_after": after,
            "total_s": round(time.perf_counter() - t0, 2),
            "behaviour": ("FAIL-OPEN: requests keep succeeding on per-process in-memory KV; "
                          "rate limits/budgets/breaker/cache are NOT shared across replicas "
                          "until KV returns; /ready is 200 + degraded."),
            "ok": (first[0] == 200 and set(statuses) == {200} and detect is not None
                   and recover is not None and after["status"] == "ok"),
        }

    def s2_primary_outage(self) -> dict:
        lock = DbLock(self.primary)
        lock.acquire()
        t0 = time.perf_counter()
        try:
            health = timed(self.http, "GET", "/health")
            rdy = self.ready()
            chat = self.chat("primary down")
            usage = self.usage()
            usage2 = self.usage()
            detect = rdy[1]
        finally:
            lock.release()
        recover = wait_until(lambda: self.ready()[0] == 200, 30, 0.5)
        chat_after = self.chat("primary back")
        return {
            "health_status": health[0],
            "ready": {"http": rdy[0], "status": rdy[2].get("status"),
                      "failed_critical": rdy[2].get("failed_critical"), "seconds": rdy[1]},
            "chat_with_api_key": {"status": chat[0], "seconds": chat[1],
                                  "error_code": (chat[2].get("error") or {}).get("code")},
            "admin_usage_summary_from_replica": {"status": usage[0], "seconds": usage[1],
                                                 "second_call_s": usage2[1]},
            "seconds_to_detect_not_ready": detect,
            "seconds_until_ready_200_after_unlock": recover,
            "chat_after": chat_after[0],
            "total_s": round(time.perf_counter() - t0, 2),
            "behaviour": ("FAIL-CLOSED for data-plane requests (API key lookup needs the "
                          "primary; no writes are accepted or silently dropped); /health stays "
                          "200 so the pod is not killed; /ready 503 pulls it out of rotation. "
                          "Admin analytics reads are served by the replica snapshot when "
                          "configured (stale by design)."),
            "ok": (health[0] == 200 and rdy[0] == 503 and chat[0] != 200 and recover is not None
                   and chat_after[0] == 200),
        }

    def s3_replica_outage(self) -> dict:
        lock = DbLock(self.replica)
        lock.acquire()
        try:
            first = self.usage()
            second = self.usage()
            rdy = self.ready()
            chat = self.chat("replica down")
            during = self.snap()
        finally:
            lock.release()
        recover = wait_until(lambda: self.ready()[2].get("status") == "ok", 20, 0.5)
        return {
            "first_admin_read": {"status": first[0], "seconds": first[1]},
            "second_admin_read": {"status": second[0], "seconds": second[1]},
            "ready_during": {"http": rdy[0], "status": rdy[2].get("status"),
                             "impaired": rdy[2].get("impaired")},
            "state_during": during, "chat_status": chat[0],
            "seconds_until_ready_ok_after_unlock": recover,
            "behaviour": ("FAIL-OPEN to primary: reads fall back automatically (the first read "
                          "pays SQLite's busy-timeout; later reads skip the replica for "
                          "REPLICA_RETRY_S); /ready degraded, still 200."),
            "ok": (first[0] == 200 and second[0] == 200 and chat[0] == 200
                   and rdy[2].get("status") == "degraded" and recover is not None),
        }

    def s4_graceful_shutdown(self) -> dict:
        h = {"Authorization": f"Bearer {self.token}"}
        self.http.patch("/admin/applications/salesforce-crm", headers=h,
                        json={"allowed_models": ["*"]})
        r = self.http.post("/admin/models", headers=h, json={
            "alias": "drill-slow", "provider": "mock", "model_id": "mock-slow",
            "input_cost_per_1k": 0.0, "output_cost_per_1k": 0.0, "enabled": True,
            "context_window": 8000, "tags": ["private"]})
        result: dict = {"model_created": r.status_code}
        holder: dict = {}

        def slow():
            c = httpx.Client(base_url=self.base, timeout=40, headers={"Connection": "close"})
            holder["res"] = timed(c, "POST", "/v1/chat/completions",
                                  headers={"X-API-Key": DEMO_KEY},
                                  json={"model": "drill-slow", "gateway": {"fallback": False},
                                        "messages": [{"role": "user", "content": "slow"}]})

        th = threading.Thread(target=slow)
        th.start()
        time.sleep(1.0)  # request is now in flight (provider sleeps up to PROVIDER_TIMEOUT_S)
        t0 = time.perf_counter()
        assert self.proc is not None
        self.proc.send_signal(signal.SIGTERM)
        probes = []
        for _ in range(25):  # fresh connections right after SIGTERM; race with listener close
            probes.append(timed(httpx.Client(base_url=self.base, timeout=2), "GET", "/ready"))
            if probes[-1][0] != 200 and len(probes) >= 3:
                break
            time.sleep(0.02)
        seen = [p[0] for p in probes]
        probe = next((p for p in probes if p[0] == 503), probes[-1])
        th.join(40)
        try:
            code = self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            code = "killed-after-30s"
        res = holder.get("res", ("none", 0, {}))
        result.update({
            "in_flight_request": {"status": res[0], "seconds": res[1],
                                  "error_code": (res[2].get("error") or {}).get("code")},
            "ready_probe_after_sigterm": {"first_503": probe[0] == 503, "statuses_seen": seen},
            "process_exit_code": code,
            "seconds_sigterm_to_exit": round(time.perf_counter() - t0, 2),
            "behaviour": ("in-flight request was allowed to finish (any HTTP status = not "
                          "dropped). /ready answers 503 'draining' only in the short window "
                          "before uvicorn closes its listener, after which connections are "
                          "refused (see statuses_seen); LBs need a preStop delay "
                          "(infra/k8s)."),
        })
        # uvicorn re-raises the captured SIGTERM after a clean shutdown, so -15 is the normal code.
        result["ok"] = (isinstance(res[0], int) and res[0] != 403 and code in (0, -15))
        return result

    # ---- driver
    def run(self) -> dict:
        self.kv.start()
        self.prepare_dbs()
        self.start_gateway()
        try:
            for name, fn in (("baseline", self.s0_baseline), ("kv_outage", self.s1_kv_outage),
                             ("primary_db_outage", self.s2_primary_outage),
                             ("replica_outage", self.s3_replica_outage),
                             ("graceful_shutdown", self.s4_graceful_shutdown)):
                print(f"-- {name} ...", flush=True)
                try:
                    self.results[name] = fn()
                except Exception as exc:  # noqa: BLE001
                    self.results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                print(f"   ok={self.results[name].get('ok')}", flush=True)
        finally:
            self.stop_gateway()
            self.kv.stop()
        return {
            "drill": "UC69 failover drill", "machine": sys.platform,
            "python": sys.version.split()[0], "port": self.port,
            "method": ("local single gateway process, SQLite files, fake Upstash on loopback; "
                       "faults = KV server stop, exclusive SQLite locks, SIGTERM"),
            "caveat": ("Local measurements only. Not evidence of RTO/RPO for Postgres, "
                       "multi-replica or cross-AZ deployments."),
            "scenarios": self.results,
            "all_ok": all(v.get("ok") for v in self.results.values()),
        }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8871)
    ap.add_argument("--json", help="write the report here")
    a = ap.parse_args()
    if a.port in (8840, 3077):
        print("refusing to use a live-server port", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="gw-drill-") as d:
        drill = Drill(free_port(a.port), Path(d))
        report = drill.run()
    print(json.dumps(report, indent=2, default=str))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=2, default=str) + "\n")
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
