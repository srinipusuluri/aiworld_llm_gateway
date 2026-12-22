"""Own-process management: fake upstream + gateway instances on free ports >= 8900.

HARD RULE: never touch the long-running live gateway (8840) / console (3077); only processes
started here (tracked by PID) are ever signalled.
"""
from __future__ import annotations

import atexit
import contextlib
import os
import random
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .envinfo import GATEWAY_DIR, GATEWAY_PY

BENCH = Path(__file__).resolve().parents[1]
WORK = BENCH / ".work"
FORBIDDEN_PORTS = {8840, 3077}
_OWN: list[subprocess.Popen] = []
_used_ports: set[int] = set()
_prng = random.Random(os.getpid())


def free_port(lo: int = 8950, hi: int = 8999) -> int:
    ports = list(range(lo, hi + 1))
    _prng.shuffle(ports)
    for p in ports:
        if p in FORBIDDEN_PORTS or p in _used_ports:
            continue
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
            except OSError:
                continue
        _used_ports.add(p)
        return p
    raise RuntimeError("no free port in 8900-8999")


def _kill(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    with contextlib.suppress(Exception):
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=5)


@atexit.register
def _cleanup() -> None:
    for p in _OWN:
        _kill(p)


def _wait_http(url: str, timeout: float = 60.0, proc: subprocess.Popen | None = None) -> None:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"process exited early rc={proc.returncode} while waiting for {url}")
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code < 500:
                if proc is not None:
                    time.sleep(0.3)
                    if proc.poll() is not None:  # port was taken by someone else's server: we answered from theirs
                        raise RuntimeError(f"own process died; {url} is served by a foreign process")
                return
            last = r.status_code
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(0.15)
    raise RuntimeError(f"timeout waiting for {url}: {last}")


class Upstream:
    """Fake OpenAI-compatible upstream subprocess."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.http = httpx.Client(timeout=10.0)

    def __enter__(self) -> Upstream:
        WORK.mkdir(exist_ok=True)
        log = open(WORK / f"upstream_{self.port}.log", "w")
        env = {**os.environ, "PYTHONPATH": str(BENCH)}
        self.proc = subprocess.Popen([sys.executable, "-m", "common.fake_upstream", "--port", str(self.port)],
                                     cwd=BENCH, env=env, stdout=log, stderr=subprocess.STDOUT)
        _OWN.append(self.proc)
        _wait_http(self.url + "/_health", 30, self.proc)
        return self

    def __exit__(self, *exc) -> None:
        self.http.close()
        if self.proc is not None:
            _kill(self.proc)
        _used_ports.discard(self.port)

    # control plane
    def configure(self, name: str, **cfg) -> dict:
        r = self.http.post(f"{self.url}/_ctl/{name}", json=cfg)
        r.raise_for_status()
        return r.json()

    def reset(self, name: str, config: bool = False) -> None:
        self.http.post(f"{self.url}/_reset/{name}", json={"config": config}).raise_for_status()

    def stats(self, name: str, records: bool = False) -> dict:
        r = self.http.get(f"{self.url}/_stats/{name}", params={"records": 1} if records else None)
        r.raise_for_status()
        return r.json()

    def base(self, name: str) -> str:
        return f"{self.url}/{name}/v1"


class Gateway:
    """Own gateway (uvicorn, single worker) wired to a fake upstream through the real adapters.

    primary   -> provider "openai" (OPENAI_BASE_URL, key present)
    secondary -> provider "ollama" (OLLAMA_BASE_URL)
    """

    def __init__(self, upstream: Upstream | None = None, env: dict | None = None, tag: str = "gw",
                 workers: int = 1) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.tag = tag
        self.upstream = upstream
        self.workers = workers
        self.secret = secrets.token_hex(24)
        self.admin_user = "bench-admin"
        self.admin_pass = "bench-admin-" + secrets.token_hex(6)
        self.demo_key = "sk-gw-bench-" + secrets.token_hex(12)
        self.extra_env = env or {}
        self.proc: subprocess.Popen | None = None
        self.workdir = WORK / f"{tag}_{self.port}"

    def environment(self) -> dict:
        e = {k: v for k, v in os.environ.items()
             if not k.endswith("_API_KEY") and not k.startswith(("OPENAI_", "ANTHROPIC_", "AWS_", "UPSTASH", "KV_"))
             and k not in ("DATABASE_URL", "VERCEL", "VERCEL_ENV")}
        e.update({
            "ENVIRONMENT": "local", "API_KEY_PEPPER": "bench-pepper-" + self.secret[:16],
            "JWT_SECRET": "bench-jwt-secret-" + self.secret, "DEMO_API_KEY": self.demo_key,
            "ADMIN_USERNAME": self.admin_user, "ADMIN_PASSWORD": self.admin_pass,
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.workdir}/gateway.db",
            "AUTO_MIGRATE": "true", "SEED_DEMO_DATA": "true", "LOG_PROMPTS": "false",
            "PYTHONPATH": str(GATEWAY_DIR), "LOG_LEVEL": "WARNING", "MOCK_FALLBACK": "false",
            # lift always-on defaults that would otherwise distort measurements
            "DEFAULT_KEY_RPM": "100000000", "DEFAULT_TENANT_RPM": "100000000",
            "LIMITS_LOOP_MAX_REPEATS": "100000000", "LIMITS_CONSUMER_THRESHOLD": "100000000",
            "LIMITS_KEY_MAX_CONCURRENT": "256", "LIMITS_MAX_CALLS_PER_RUN": "100000000",
            "AUTH_RATE_LIMIT_PER_MIN": "100000", "REQUEST_DEADLINE_S": "50",
        })
        if self.upstream is not None:
            e["OPENAI_API_KEY"] = "sk-fake-upstream-key"
            e["OPENAI_BASE_URL"] = self.upstream.base("primary")
            e["OLLAMA_BASE_URL"] = self.upstream.base("secondary")
        e.update({k: str(v) for k, v in self.extra_env.items()})
        return e

    def __enter__(self) -> Gateway:
        import shutil
        shutil.rmtree(self.workdir, ignore_errors=True)  # fresh sqlite DB every start
        self.workdir.mkdir(parents=True, exist_ok=True)
        log = open(self.workdir / "gateway.log", "w")
        cmd = [str(GATEWAY_PY), "-m", "uvicorn", "gateway.main:app", "--host", "127.0.0.1",
               "--port", str(self.port), "--workers", str(self.workers), "--log-level", "warning",
               "--no-access-log"]
        self.proc = subprocess.Popen(cmd, cwd=self.workdir, env=self.environment(),
                                     stdout=log, stderr=subprocess.STDOUT)
        _OWN.append(self.proc)
        try:
            _wait_http(self.url + "/health", 90, self.proc)
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc) -> None:
        if self.proc is not None:
            _kill(self.proc)
        _used_ports.discard(self.port)
