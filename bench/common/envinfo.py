"""Environment fingerprint embedded in every results JSON."""
from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATEWAY_DIR = ROOT / "apps" / "gateway"
GATEWAY_PY = GATEWAY_DIR / ".venv" / "bin" / "python"


def code_hash() -> str:
    """sha256 over (relative path, bytes) of apps/gateway/gateway/**/*.py (git-less code identity)."""
    h = hashlib.sha256()
    for p in sorted((GATEWAY_DIR / "gateway").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(str(p.relative_to(GATEWAY_DIR)).encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def cpu_model() -> str:
    if sys.platform == "darwin":
        return _sh(["sysctl", "-n", "machdep.cpu.brand_string"])
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except Exception:  # noqa: BLE001
        pass
    return platform.processor()


def ram_gb() -> float | None:
    try:
        import psutil
        return round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:  # noqa: BLE001
        return None


def gateway_packages() -> dict[str, str]:
    code = ("import importlib.metadata as m,json;"
            "names=['fastapi','starlette','uvicorn','pydantic','httpx','sqlalchemy','aiosqlite'];"
            "print(json.dumps({n:m.version(n) for n in names}))")
    out = _sh([str(GATEWAY_PY), "-c", code])
    try:
        import json
        d = json.loads(out)
    except Exception:  # noqa: BLE001
        d = {}
    d["python"] = _sh([str(GATEWAY_PY), "-c", "import platform;print(platform.python_version())"])
    return d


def bench_packages() -> dict[str, str]:
    import importlib.metadata as m
    out = {}
    for n in ("numpy", "scipy", "pandas", "matplotlib", "httpx"):
        try:
            out[n] = m.version(n)
        except Exception:  # noqa: BLE001
            pass
    out["python"] = platform.python_version()
    return out


def collect(mode: str) -> dict:
    try:
        load1, load5, load15 = os.getloadavg()
    except OSError:
        load1 = load5 = load15 = float("nan")
    info = {
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "cpu_model": cpu_model(),
        "cpu_cores_logical": os.cpu_count(),
        "ram_gb": ram_gb(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_bench": platform.python_version(),
        "bench_packages": bench_packages(),
        "gateway_packages": gateway_packages(),
        "gateway_code_sha256": code_hash(),
        "loadavg_at_start": [load1, load5, load15],
    }
    if load1 > 2.0:
        info["warning"] = (f"1-minute load average at start was {load1:.2f} (> 2.0): machine not idle, "
                           "latency numbers may be inflated")
    return info
