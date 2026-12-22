"""UC70: backup, restore and verification.

Formats
  sqlite   a consistent copy made with the sqlite3 backup API (safe while the DB is in use).
  archive  portable zip: manifest.json + tables/<name>.ndjson (one JSON row per line) for
           EVERY gateway table, with per-table row counts and SHA-256 checksums, and a manifest
           checksum. Works for SQLite and Postgres. Secret-bearing columns (api key HMAC hashes,
           admin password hashes, encrypted BYOK blobs) are exported exactly as stored (still
           hashed/encrypted); the archive must nevertheless be protected like the database.
  pgdump   pg_dump -Fc / pg_restore wrapper (only when the tools are on PATH).

The gateway's own secrets (API_KEY_PEPPER, JWT_SECRET, encryption keys) are NOT in any backup;
without the same pepper restored API keys will not verify. See docs/runbooks/restore.md.
"""
from __future__ import annotations

import base64
import hashlib
import importlib
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import __version__
from ..storage.sql import tables as t
from ..storage.sql.db import make_engine, normalize_url
from ..storage.sql.store import SqlStore

FORMAT = "llm-gateway-archive/1"
BATCH = 500
SECRET_COLUMNS = {"api_keys": ["key_hash"], "admin_users": ["password_hash"]}


class BackupError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- row codec
def _enc(v: Any) -> Any:
    if isinstance(v, datetime):
        return {"$dt": v.astimezone(UTC).isoformat() if v.tzinfo else v.isoformat()}
    if isinstance(v, bytes | bytearray | memoryview):
        return {"$b64": base64.b64encode(bytes(v)).decode()}
    return v


def _dec(v: Any) -> Any:
    if isinstance(v, dict) and len(v) == 1:
        if "$dt" in v:
            return datetime.fromisoformat(v["$dt"])
        if "$b64" in v:
            return base64.b64decode(v["$b64"])
    return v


def _line(row: dict[str, Any]) -> bytes:
    return (json.dumps({k: _enc(v) for k, v in row.items()}, sort_keys=True,
                       separators=(",", ":"), default=str) + "\n").encode()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


_LOADED = False


def _load_table_modules() -> None:
    """Import every module that defines tables on the shared metadata (several feature
    stores register theirs lazily), so backup/restore see the complete schema even in a
    fresh CLI process."""
    global _LOADED
    if _LOADED:
        return
    import pkgutil

    import gateway as pkg

    for m in pkgutil.walk_packages(pkg.__path__, "gateway."):
        if m.ispkg or m.name.startswith(("gateway.cli", "gateway.main")):
            continue
        try:
            src = Path(importlib.util.find_spec(m.name).origin).read_text()  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            continue
        if "sa.Table(" in src or "sa.Table (" in src:
            try:
                importlib.import_module(m.name)
            except Exception:  # noqa: BLE001, S110
                pass
    _LOADED = True


def _tables() -> list[sa.Table]:
    """All gateway tables (complete even for lazily registered feature tables)."""
    _load_table_modules()
    SqlStore(make_engine("sqlite+aiosqlite://"))  # no connection; registration only
    return list(t.metadata.sorted_tables)


def _manifest_digest(m: dict[str, Any]) -> str:
    body = {k: v for k, v in m.items() if k != "manifest_sha256"}
    return _sha(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())


# ----------------------------------------------------------------------------- export
async def export_archive(engine: AsyncEngine, out_path: str | Path, *,
                         note: str | None = None) -> dict[str, Any]:
    """Write a consistent archive of every table and return its manifest."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tables = _tables()
    manifest: dict[str, Any] = {
        "format": FORMAT, "gateway_version": __version__,
        "created_at": datetime.now(UTC).isoformat(),
        "dialect": engine.dialect.name, "note": note,
        "secrets": ("api_keys.key_hash and admin_users.password_hash are HMAC/bcrypt-style "
                    "hashes as stored; BYOK/encrypted columns are exported still encrypted. "
                    "Pepper/JWT/encryption keys are NOT included."),
        "tables": {},
    }
    tmp = out.with_suffix(out.suffix + ".part")
    conn_kwargs = {"isolation_level": "REPEATABLE READ"} if engine.dialect.name == "postgresql" \
        else {}
    async with engine.connect() as conn:
        if conn_kwargs:
            conn = await conn.execution_options(**conn_kwargs)
        async with conn.begin():
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                for table in tables:
                    h = hashlib.sha256()
                    n = 0
                    buf = io.BytesIO()
                    res = await conn.stream(sa.select(table))
                    async for row in res.mappings():
                        b = _line(dict(row))
                        h.update(b)
                        buf.write(b)
                        n += 1
                    zf.writestr(f"tables/{table.name}.ndjson", buf.getvalue())
                    manifest["tables"][table.name] = {
                        "rows": n, "sha256": h.hexdigest(),
                        "columns": [c.name for c in table.columns]}
                manifest["manifest_sha256"] = _manifest_digest(manifest)
                zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
    os.replace(tmp, out)
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    manifest["archive_sha256"] = file_sha256(out)
    manifest["archive_bytes"] = out.stat().st_size
    return manifest


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------- verify
def verify_archive(path: str | Path) -> dict[str, Any]:
    """Offline integrity check: manifest digest, per-table checksum and row count."""
    rep: dict[str, Any] = {"format": "archive", "path": str(path), "ok": False, "problems": [],
                           "tables": {}, "archive_sha256": None}
    try:
        rep["archive_sha256"] = file_sha256(path)
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        rep["problems"].append(f"cannot open archive: {exc}")
        return rep
    with zf:
        if "manifest.json" not in zf.namelist():
            rep["problems"].append("manifest.json missing")
            return rep
        m = json.loads(zf.read("manifest.json"))
        rep["manifest"] = {k: m.get(k) for k in ("format", "gateway_version", "created_at",
                                                  "dialect")}
        if m.get("format") != FORMAT:
            rep["problems"].append(f"unsupported format {m.get('format')!r}")
        if m.get("manifest_sha256") != _manifest_digest(m):
            rep["problems"].append("manifest checksum mismatch")
        for name, meta in m.get("tables", {}).items():
            entry = f"tables/{name}.ndjson"
            info: dict[str, Any] = {"expected_rows": meta["rows"], "ok": False}
            rep["tables"][name] = info
            if entry not in zf.namelist():
                info["error"] = "member missing"
                rep["problems"].append(f"{name}: member missing")
                continue
            data = zf.read(entry)
            rows = data.count(b"\n")
            info.update(rows=rows, sha256_ok=_sha(data) == meta["sha256"])
            info["ok"] = rows == meta["rows"] and info["sha256_ok"]
            if not info["ok"]:
                rep["problems"].append(f"{name}: rows/checksum mismatch")
    rep["total_rows"] = sum(v.get("rows", 0) for v in rep["tables"].values())
    rep["ok"] = not rep["problems"]
    return rep


async def table_counts(engine: AsyncEngine) -> dict[str, int]:
    out: dict[str, int] = {}
    async with engine.connect() as conn:
        for table in _tables():
            out[table.name] = int(
                (await conn.execute(sa.select(sa.func.count()).select_from(table))).scalar_one())
    return out


# ----------------------------------------------------------------------------- import
async def import_archive(path: str | Path, engine: AsyncEngine, *, force: bool = False
                         ) -> dict[str, int]:
    """Restore an archive into `engine` (schema is created if missing). Refuses a non-empty
    target unless force=True (which clears every gateway table first)."""
    rep = verify_archive(path)
    if not rep["ok"]:
        raise BackupError(f"archive failed verification: {rep['problems'][:3]}")
    tables = _tables()  # must run before init(): it registers every feature table
    store = SqlStore(engine)
    await store.init(create_schema=True)
    with zipfile.ZipFile(path) as zf:
        unknown = sorted(set(json.loads(zf.read("manifest.json"))["tables"])
                         - {tb.name for tb in tables})
    if unknown:
        raise BackupError(f"archive has tables this build does not know: {unknown}")
    existing = await table_counts(engine)
    if any(existing.values()) and not force:
        raise BackupError("target database is not empty (use --force to overwrite)")
    restored: dict[str, int] = {}
    with zipfile.ZipFile(path) as zf:
        m = json.loads(zf.read("manifest.json"))
        async with engine.begin() as conn:
            if force:
                for table in reversed(tables):
                    await conn.execute(sa.delete(table))
            for table in tables:
                meta = m["tables"].get(table.name)
                if meta is None:
                    continue  # table added after the backup was taken
                known = {c.name for c in table.columns}
                batch: list[dict[str, Any]] = []
                n = 0
                for raw in zf.read(f"tables/{table.name}.ndjson").splitlines():
                    row = {k: _dec(v) for k, v in json.loads(raw).items() if k in known}
                    batch.append(row)
                    n += 1
                    if len(batch) >= BATCH:
                        await conn.execute(sa.insert(table), batch)
                        batch = []
                if batch:
                    await conn.execute(sa.insert(table), batch)
                restored[table.name] = n
    return restored


async def restore_test(path: str | Path) -> dict[str, Any]:
    """Restore the archive into a throwaway SQLite DB and compare counts with the manifest."""
    with tempfile.TemporaryDirectory(prefix="gw-restore-test-") as d:
        engine = make_engine(f"sqlite+aiosqlite:///{d}/restore.db")
        try:
            restored = await import_archive(path, engine)
            counts = await table_counts(engine)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        finally:
            await engine.dispose()
    with zipfile.ZipFile(path) as zf:
        expect = {k: v["rows"] for k, v in json.loads(zf.read("manifest.json"))["tables"].items()}
    mismatched = {k: {"expected": v, "restored": counts.get(k)} for k, v in expect.items()
                  if counts.get(k) != v}
    return {"ok": not mismatched, "restored_rows": sum(restored.values()),
            "tables": len(restored), "mismatched": mismatched}


async def verification_report(path: str | Path, *, live_engine: AsyncEngine | None = None
                              ) -> dict[str, Any]:
    """Archive integrity + temp-DB restore test (+ optional comparison with the live DB)."""
    rep = verify_archive(path)
    rep["restore_test"] = await restore_test(path) if rep["ok"] else {
        "ok": False, "error": "skipped: archive failed integrity check"}
    if live_engine is not None and rep["ok"]:
        live = await table_counts(live_engine)
        arc = {k: v["rows"] for k, v in rep["tables"].items()}
        # Live tables keep changing (request logs), so this is informational only.
        rep["live_vs_archive_rows"] = {
            k: {"archive": arc.get(k), "live": live.get(k)} for k in sorted(set(arc) | set(live))
            if arc.get(k) != live.get(k)}
    rep["ok"] = bool(rep["ok"] and rep["restore_test"]["ok"])
    return rep


# ----------------------------------------------------------------------------- sqlite file
def sqlite_path(url: str) -> str:
    u = make_url(normalize_url(url))
    if not u.drivername.startswith("sqlite") or not u.database or u.database == ":memory:":
        raise BackupError("not a file-backed SQLite URL")
    return u.database


def sqlite_backup(src: str | Path, dst: str | Path) -> dict[str, Any]:
    """Consistent online copy via the sqlite3 backup API."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise BackupError(f"{dst} already exists")
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    return {"format": "sqlite", "path": str(dst), "bytes": dst.stat().st_size,
            "sha256": file_sha256(dst)}


def sqlite_verify(path: str | Path) -> dict[str, Any]:
    rep: dict[str, Any] = {"format": "sqlite", "path": str(path), "ok": False, "problems": [],
                           "tables": {}, "sha256": None}
    try:
        rep["sha256"] = file_sha256(path)
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except (OSError, sqlite3.Error) as exc:
        rep["problems"].append(str(exc))
        return rep
    try:
        integrity = c.execute("PRAGMA integrity_check").fetchall()
        rep["integrity_check"] = [r[0] for r in integrity][:5]
        if rep["integrity_check"] != ["ok"]:
            rep["problems"].append("integrity_check failed")
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in _tables():
            if table.name not in have:
                rep["problems"].append(f"table missing: {table.name}")
                continue
            rep["tables"][table.name] = {
                "rows": c.execute(f'SELECT count(*) FROM "{table.name}"').fetchone()[0]}
    except sqlite3.Error as exc:
        rep["problems"].append(f"{type(exc).__name__}: {exc}")
    finally:
        c.close()
    rep["total_rows"] = sum(v["rows"] for v in rep["tables"].values())
    rep["ok"] = not rep["problems"]
    return rep


def sqlite_restore(src: str | Path, dst: str | Path, *, force: bool = False) -> dict[str, Any]:
    rep = sqlite_verify(src)
    if not rep["ok"]:
        raise BackupError(f"backup failed verification: {rep['problems'][:3]}")
    dst = Path(dst)
    if dst.exists() and not force:
        raise BackupError(f"{dst} exists (use --force to overwrite)")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".restoring")
    tmp.unlink(missing_ok=True)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(tmp))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    for suffix in ("-wal", "-shm", "-journal"):  # stale sidecars of the replaced DB
        Path(str(dst) + suffix).unlink(missing_ok=True)
    os.replace(tmp, dst)
    return {"restored_to": str(dst), "total_rows": rep["total_rows"]}


# ----------------------------------------------------------------------------- pg_dump
def pg_tools_available() -> bool:
    return bool(shutil.which("pg_dump") and shutil.which("pg_restore"))


def _pg_dsn(url: str) -> str:
    u = make_url(normalize_url(url)).set(drivername="postgresql")
    return u.render_as_string(hide_password=False)


def pg_dump(url: str, dst: str | Path) -> dict[str, Any]:
    if not shutil.which("pg_dump"):
        raise BackupError("pg_dump not found on PATH")
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--file", str(dst),
                        _pg_dsn(url)], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise BackupError(f"pg_dump failed: {r.stderr.strip()[:300]}")
    return {"format": "pgdump", "path": str(dst), "bytes": dst.stat().st_size,
            "sha256": file_sha256(dst)}


def pg_verify(path: str | Path) -> dict[str, Any]:
    rep: dict[str, Any] = {"format": "pgdump", "path": str(path), "ok": False, "problems": [],
                           "sha256": file_sha256(path)}
    if not shutil.which("pg_restore"):
        rep["problems"].append("pg_restore not found; cannot list archive")
        return rep
    r = subprocess.run(["pg_restore", "--list", str(path)], capture_output=True, text=True,
                       timeout=300)
    if r.returncode != 0:
        rep["problems"].append(r.stderr.strip()[:300])
    else:
        rep["toc_entries"] = len([x for x in r.stdout.splitlines() if x and x[0] != ";"])
        rep["ok"] = True
    return rep


def pg_restore(path: str | Path, url: str, *, force: bool = False) -> dict[str, Any]:
    if not shutil.which("pg_restore"):
        raise BackupError("pg_restore not found on PATH")
    cmd = ["pg_restore", "--no-owner", "--dbname", _pg_dsn(url)]
    if force:
        cmd += ["--clean", "--if-exists"]
    r = subprocess.run(cmd + [str(path)], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise BackupError(f"pg_restore failed: {r.stderr.strip()[:300]}")
    return {"restored_to": "postgres"}


# ----------------------------------------------------------------------------- detection
def detect_format(path: str | Path) -> str:
    p = Path(path)
    with open(p, "rb") as f:
        head = f.read(16)
    if head.startswith(b"SQLite format 3"):
        return "sqlite"
    if head.startswith(b"PK"):
        return "archive"
    if head.startswith(b"PGDMP"):
        return "pgdump"
    raise BackupError(f"unrecognised backup format: {p}")


async def verify_any(path: str | Path) -> dict[str, Any]:
    fmt = detect_format(path)
    if fmt == "archive":
        return await verification_report(path)
    if fmt == "sqlite":
        return sqlite_verify(path)
    return pg_verify(path)
