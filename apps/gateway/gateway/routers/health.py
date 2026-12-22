"""Health routes. /health and /version are dependency-free; /ready checks storage + KV."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import __version__
from ..auth.dependencies import get_current_identity
from ..contracts.errors import GatewayError
from ..deps import require_ready
from ..ha.readiness import run_checks

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


async def _optional_admin(request: Request) -> bool:
    """True only for an authenticated platform_admin / tenant_admin. Any auth failure
    simply means 'treat as anonymous' (this route is public)."""
    try:
        ident = await get_current_identity(request)
    except GatewayError:
        return False
    return bool({"platform_admin", "tenant_admin"} & set(ident.roles))


@router.get("/ready", dependencies=[Depends(require_ready)])
async def ready(request: Request, deep: bool = False) -> JSONResponse:
    """Dependency-aware readiness. 200 for ok/degraded, 503 for not_ready (DB down, schema
    behind, draining). `?deep=1` (admin only) adds a provider reachability check; it never
    calls the mock provider over the network and never sends credentials or completions."""
    st = request.app.state
    s = st.settings
    is_admin = await _optional_admin(request)
    rep = await run_checks(request.app, deep=deep and is_admin)
    code = rep["http_status"]
    if not is_admin:
        return JSONResponse({"status": rep["status"]}, status_code=code)
    checks = rep["checks"]
    url = s.effective_database_url
    body = {
        "status": rep["status"],
        "db": "ok" if checks["db"]["ok"] else "error",
        "kv": s.kv_backend,
        "kv_ok": bool(checks["kv"]["ok"]),
        "kv_degraded": bool(checks["kv"].get("degraded")),
        "storage": (
            "sqlite-ephemeral" if s.ephemeral_storage
            else "postgres" if url.startswith("postgresql")
            else "sqlite"
        ),
        "providers": dict(st.providers.status()),
        "ephemeral": s.ephemeral_storage,
        "mock_fallback_active": bool(s.effective_mock_fallback),
        "draining": rep["draining"],
        "failed_critical": rep["failed_critical"],
        "impaired": rep["impaired"],
        "checks": checks,
    }
    return JSONResponse(body, status_code=code)


@router.get("/version")
async def version() -> dict:
    return {"version": __version__, "name": "llm-gateway"}
