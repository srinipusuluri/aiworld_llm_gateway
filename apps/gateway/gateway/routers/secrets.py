"""UC55 secrets admin API (/admin/secrets/*). Platform-admin only; values are NEVER returned:
list shows masked references, test-resolve / rotate report ok/fail + a stable error code."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..authz import require
from ..contracts.identity import Identity
from ..secrets import SCHEMES, SecretResolver, get_resolver, is_ref, mask_ref, scheme_of
from .admin_common import invalid, log_action, not_found

router = APIRouter(prefix="/admin/secrets", tags=["admin:secrets"])
Manager = Annotated[Identity, Depends(require("secrets:manage"))]

DEFAULT_FILE_DIRS = ("/run/secrets", "/etc/secrets", "/var/run/secrets")


class RefIn(BaseModel):
    name: str | None = Field(None, description="a configured setting, e.g. jwt_secret")
    ref: str | None = Field(None, max_length=512, description="an ad-hoc reference to check")


class RefStatus(BaseModel):
    name: str
    scheme: str
    reference: str  # masked
    cached: bool = False
    age_s: float | None = None
    version: int = 0


class ResolveResult(BaseModel):
    ok: bool
    scheme: str
    reference: str  # masked
    error: str | None = None  # stable code, never the value or backend body
    version: int | None = None


def _resolver(request: Request) -> SecretResolver:
    return get_resolver()


def _target(request: Request, body: RefIn) -> tuple[str, str]:
    refs = request.app.state.settings.secret_refs
    if body.name:
        if body.name not in refs:
            raise not_found("Secret reference")
        return body.name, refs[body.name]
    if not body.ref or not is_ref(body.ref):
        raise invalid(f"provide 'name' or a 'ref' using one of: {', '.join(SCHEMES)}")
    if scheme_of(body.ref) == "file":
        s = request.app.state.settings
        dirs = [d.strip() for d in (s.secrets_file_allowed_dirs or "").split(",") if d.strip()]
        rp = Path(body.ref.partition(":")[2]).resolve()
        if not any(rp.is_relative_to(Path(d).resolve()) for d in (dirs or DEFAULT_FILE_DIRS)):
            raise invalid("file references must be under an allowed secrets directory")
    return "adhoc", body.ref


@router.get("/references", response_model=list[RefStatus])
async def list_references(request: Request, _: Manager):
    r = _resolver(request)
    out = []
    for name, ref in sorted(request.app.state.settings.secret_refs.items()):
        info = r.cache_info(ref)
        out.append(RefStatus(name=name, scheme=scheme_of(ref), reference=mask_ref(ref),
                             cached=info["cached"], age_s=info.get("age_s"),
                             version=info.get("version", 0)))
    return out


@router.post("/test-resolve", response_model=ResolveResult)
async def test_resolve(body: RefIn, request: Request, identity: Manager):
    name, ref = _target(request, body)
    r = _resolver(request)
    import asyncio
    ok, err = await asyncio.to_thread(r.test, ref)
    await log_action(request, identity, "secrets:test", f"secret:{name}")
    return ResolveResult(ok=ok, scheme=scheme_of(ref), reference=mask_ref(ref), error=err,
                         version=r.version(ref) if ok else None)


@router.post("/rotate", response_model=ResolveResult)
async def rotate(body: RefIn, request: Request, identity: Manager):
    """Drop the cached value and re-fetch now (use after rotating at the source). Startup
    values (pepper, JWT secret, DB URL) need a restart; provider keys pick it up live."""
    name, ref = _target(request, body)
    r = _resolver(request)
    r.invalidate(ref)
    import asyncio
    ok, err = await asyncio.to_thread(r.test, ref)
    await log_action(request, identity, "secrets:rotate", f"secret:{name}")
    return ResolveResult(ok=ok, scheme=scheme_of(ref), reference=mask_ref(ref), error=err,
                         version=r.version(ref) if ok else None)
