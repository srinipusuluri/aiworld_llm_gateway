"""G6 HA/DR admin API (platform_admin only): /admin/ha/*.

  GET  /admin/ha/status                  failover state (KV fallback, replica), draining flag
  POST /admin/ha/backup                  export archive to BACKUP_DIR + verification report
  GET  /admin/ha/backups                 list archives in BACKUP_DIR
  GET  /admin/ha/backups/{name}/download stream an archive (contains hashed secrets as stored)
  POST /admin/ha/verify                  live verification: export, checksums, temp-DB restore test
"""
from __future__ import annotations

import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..ha import backup as bk
from .admin_common import log_action, not_found, store_of

router = APIRouter(prefix="/admin/ha", tags=["ha"])

PlatformOnly = Annotated[Identity, Depends(require("tenants:manage"))]
_NAME_RE = re.compile(r"^gateway-[0-9TZ]{16}(-[a-z0-9]{1,8})?\.zip$")


def _dir(request: Request) -> Path:
    s = request.app.state.settings
    d = (Path(s.backup_dir) if s.backup_dir
         else Path(tempfile.gettempdir()) / f"gateway-backups-{os.getuid()}"
         if hasattr(os, "getuid") else Path(tempfile.gettempdir()) / "gateway-backups")
    if d.is_symlink():
        raise GatewayError("internal_error", "backup directory must not be a symlink", status=500)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:  # archives hold key hashes / BYOK ciphertext: owner-only, whatever the umask was
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _engine(request: Request):
    return store_of(request).engine


@router.get("/status")
async def ha_status(request: Request, _: PlatformOnly) -> dict[str, Any]:
    st = request.app.state
    kv_status = getattr(st.kv, "status", None)
    rep = getattr(st.store, "replica_state", None)
    return {
        "draining": bool(getattr(st, "draining", False)),
        "kv": kv_status() if callable(kv_status) else {
            "mode": "primary", "degraded": False, "fallback_enabled": False},
        "replica": rep.status() if rep is not None else {"configured": False},
    }


@router.post("/backup", status_code=201)
async def create_backup(request: Request, identity: PlatformOnly) -> dict[str, Any]:
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = _dir(request) / f"gateway-{ts}.zip"
    if path.exists():
        path = path.with_name(f"gateway-{ts}-{request.state.request_id[-6:].lower()}.zip")
    engine = _engine(request)
    manifest = await bk.export_archive(engine, path, note=f"admin:{identity.subject}")
    report = await bk.verification_report(path, live_engine=engine)
    await log_action(request, identity, "ha:backup", path.name)
    return {
        "name": path.name, "path": str(path), "bytes": manifest["archive_bytes"],
        "archive_sha256": manifest["archive_sha256"], "dialect": manifest["dialect"],
        "rows": {k: v["rows"] for k, v in manifest["tables"].items()},
        "verification": _slim(report),
        "note": ("Archive holds hashed/encrypted secrets as stored. On serverless hosts the "
                 "backup dir is ephemeral: download it immediately."),
    }


@router.get("/backups")
async def list_backups(request: Request, _: PlatformOnly) -> dict[str, Any]:
    items = [{"name": p.name, "bytes": p.stat().st_size,
              "modified": datetime.fromtimestamp(p.stat().st_mtime, UTC).isoformat()}
             for p in sorted(_dir(request).glob("gateway-*.zip"), reverse=True)
             if _NAME_RE.match(p.name)]
    return {"items": items}


@router.get("/backups/{name}/download")
async def download_backup(name: str, request: Request, identity: PlatformOnly):
    if not _NAME_RE.match(name):
        raise not_found("Backup")
    path = _dir(request) / name
    if not path.is_file():
        raise not_found("Backup")
    await log_action(request, identity, "ha:backup_download", name)
    return FileResponse(path, media_type="application/zip", filename=name,
                        headers={"X-Archive-SHA256": bk.file_sha256(path)})


@router.post("/verify")
async def verify_live(request: Request, identity: PlatformOnly) -> dict[str, Any]:
    """Export the live DB to a temp archive and prove it is restorable (temp SQLite DB)."""
    engine = _engine(request)
    with tempfile.TemporaryDirectory(prefix="gw-verify-") as d:
        path = Path(d) / "verify.zip"
        try:
            await bk.export_archive(engine, path, note="verify")
        except Exception as exc:  # noqa: BLE001
            raise GatewayError("internal_error", f"export failed: {type(exc).__name__}") from exc
        report = await bk.verification_report(path, live_engine=engine)
    await log_action(request, identity, "ha:verify", "live")
    return _slim(report)


def _slim(report: dict[str, Any]) -> dict[str, Any]:
    """Verification report with row counts, checksum and restore-test result."""
    return {
        "ok": report["ok"],
        "archive_sha256": report.get("archive_sha256"),
        "integrity_ok": not report.get("problems"),
        "problems": report.get("problems", []),
        "total_rows": report.get("total_rows"),
        "tables": {k: {"rows": v.get("rows"), "expected_rows": v.get("expected_rows"),
                       "checksum_ok": v.get("sha256_ok")}
                   for k, v in report.get("tables", {}).items()},
        "restore_test": report.get("restore_test"),
        "live_vs_archive_rows": report.get("live_vs_archive_rows", {}),
    }
