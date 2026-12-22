"""Tool Gateway service: authorize -> validate -> rate limit -> approve -> execute -> redact."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from ..authz import Decision, audit
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id
from ..guardrails.pii import redact_text
from . import builtin, ssrf
from .schema import check_schema, validate

KINDS = ("builtin", "http", "mcp_http")
RISKS = ("low", "medium", "high")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
RESERVED_NAMES = {"approvals", "invocations", "execute_batch", "execute-batch"}
SECRET_PREFIX = "TOOL_SECRET_"
SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "x-api-key", "cookie", "api-key"}
MAX_OUTPUT_BYTES = 16_384
MAX_UPSTREAM_BYTES = 262_144
DEFAULT_TIMEOUT_S = 10.0
MAX_TIMEOUT_S = 30.0
APPROVAL_PENDING_TTL_S = 900
APPROVAL_TOKEN_TTL_S = 300

_STATUS_BY_CODE = {"permission_denied": "denied", "approval_invalid": "denied",
                   "invalid_request": "invalid", "rate_limit_exceeded": "rate_limited",
                   "ssrf_blocked": "blocked", "not_found": "not_found",
                   "tool_error": "error", "tool_timeout": "error"}


def args_hash(name: str, arguments: dict) -> str:
    raw = json.dumps({"tool": name, "args": arguments}, sort_keys=True, separators=(",", ":"),
                     default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _tok_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def validate_definition(rec: dict) -> None:
    """Raise GatewayError(invalid_request) if a registry record is unsafe or malformed."""
    def bad(msg: str) -> GatewayError:
        return GatewayError("invalid_request", msg)

    name = rec["name"]
    if not NAME_RE.match(name) or name in RESERVED_NAMES:
        raise bad("name must match ^[a-z][a-z0-9_]{1,62}$ and not be reserved")
    if rec["kind"] not in KINDS:
        raise bad(f"kind must be one of {KINDS}")
    if rec["risk_level"] not in RISKS:
        raise bad(f"risk_level must be one of {RISKS}")
    if not 1 <= rec["rate_limit_per_min"] <= 100_000:
        raise bad("rate_limit_per_min out of range")
    try:
        check_schema(rec["input_schema"])
    except ValueError as exc:
        raise bad(f"input_schema: {exc}") from exc
    if rec["input_schema"].get("type") not in (None, "object"):
        raise bad("input_schema must describe an object")
    cfg = rec["config"]
    timeout = cfg.get("timeout_s", DEFAULT_TIMEOUT_S)
    if not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_TIMEOUT_S:
        raise bad(f"config.timeout_s must be in (0, {MAX_TIMEOUT_S}]")
    if rec["kind"] == "builtin":
        if cfg.get("impl", name) not in builtin.IMPLS:
            raise bad("unknown builtin impl")
        return
    url = cfg.get("url")
    if not isinstance(url, str):
        raise bad("config.url is required for http/mcp_http tools")
    if cfg.get("method", "GET").upper() not in ("GET", "POST") or \
            (rec["kind"] == "mcp_http" and cfg.get("method", "POST").upper() != "POST"):
        raise bad("config.method must be GET or POST (POST for mcp_http)")
    probe = re.sub(r"\{[a-z_][a-z0-9_]*\}", "x", url)
    try:
        ssrf.check_url_syntax(probe, cfg.get("allowed_hosts"))
    except GatewayError as exc:
        raise bad(exc.message) from exc
    for hname, spec in (cfg.get("headers") or {}).items():
        if isinstance(spec, dict):
            env = str(spec.get("env", ""))
            if not re.fullmatch(SECRET_PREFIX + r"[A-Z0-9_]+", env):
                raise bad(f"header secret env name must start with {SECRET_PREFIX}")
        elif isinstance(spec, str):
            if hname.lower() in SENSITIVE_HEADERS:
                raise bad(f"literal value for sensitive header '{hname}' is not allowed; "
                          f"reference an env secret: {{\"env\": \"{SECRET_PREFIX}NAME\"}}")
        else:
            raise bad("header values must be strings or {env, prefix} references")


def secret_header_envs(cfg: dict | None) -> list[str]:
    """Env names referenced by header secret references in a tool config."""
    return [str(spec.get("env", "")) for spec in ((cfg or {}).get("headers") or {}).values()
            if isinstance(spec, dict)]


def tenant_secret_prefix(tenant: str) -> str:
    return f"{SECRET_PREFIX}{re.sub('[^A-Z0-9]+', '_', tenant.upper())}_"


def check_secret_binding(tenant: str, cfg: dict | None) -> None:
    """A tool carrying a secret must (1) only reference this tenant's TOOL_SECRET_<TENANT>_*
    namespace and (2) pin allowed_hosts so the secret cannot be sent to an arbitrary host."""
    envs = secret_header_envs(cfg)
    if not envs:
        return
    prefix = tenant_secret_prefix(tenant)
    for env in envs:
        if not env.startswith(prefix) or len(env) == len(prefix):
            raise GatewayError("invalid_request",
                               f"header secret env name must start with {prefix} for tenant "
                               f"'{tenant}'")
    hosts = [str(h).strip() for h in (cfg or {}).get("allowed_hosts") or []]
    if not hosts or any(h in ("", "*") or h.startswith("*") and h.count(".") < 2
                        for h in hosts):
        raise GatewayError("invalid_request",
                           "tools that carry a secret header require config.allowed_hosts "
                           "pinned to specific hosts")


def caller_allowed(identity: Identity, rec: dict) -> tuple[bool, str]:
    if not rec["enabled"]:
        return False, "tool is disabled"
    roles = rec.get("allowed_roles") or []
    if roles and "platform_admin" not in identity.roles and not (identity.roles & set(roles)):
        return False, "role not allowed for this tool"
    apps = rec.get("allowed_apps") or []
    if apps and "platform_admin" not in identity.roles and identity.application_id not in apps:
        return False, "application not allowed for this tool"
    return True, ""


def to_openai(rec: dict) -> dict:
    return {"type": "function",
            "function": {"name": rec["name"], "description": rec["description"],
                         "parameters": rec["input_schema"] or {"type": "object"}},
            "gateway": {"kind": rec["kind"], "requires_approval": rec["requires_approval"],
                        "risk_level": rec["risk_level"],
                        "rate_limit_per_min": rec["rate_limit_per_min"]}}


def public_record(rec: dict) -> dict:
    out = {k: v for k, v in rec.items() if k not in ("created_at", "updated_at")}
    out["created_at"] = rec["created_at"].isoformat() if rec.get("created_at") else None
    out["updated_at"] = rec["updated_at"].isoformat() if rec.get("updated_at") else None
    return out


def _walk_redact(value: Any, types, state, counts: dict[str, int]) -> Any:
    if isinstance(value, str):
        res = redact_text(value, types or None, state)
        for f in res.findings:
            counts[f.type] = counts.get(f.type, 0) + 1
        return res.text
    if isinstance(value, list):
        return [_walk_redact(v, types, state, counts) for v in value]
    if isinstance(value, dict):
        return {k: _walk_redact(v, types, state, counts) for k, v in value.items()}
    return value


class ToolService:
    def __init__(self, app) -> None:
        self.app = app
        st = app.state
        self.store, self.settings = st.store, st.settings
        self.http = getattr(st, "egress_http", None) or st.http
        self.limiter, self.engine = st.rate_limiter, st.engine
        self.repo = st.store.tools

    # ------------------------------------------------------------ invoke
    async def invoke(self, identity: Identity, name: str, arguments: Any,
                     approval_token: str | None, request_id: str | None) -> dict:
        """Returns {http_status, body}. Raises GatewayError for denials/errors (after logging)."""
        t0 = time.perf_counter()
        tenant = identity.effective_tenant_id
        ahash = args_hash(name, arguments if isinstance(arguments, dict) else {"_": str(arguments)})
        info: dict[str, Any] = {"pii": {}, "bytes": 0}
        try:
            out = await self._invoke(identity, tenant, name, arguments, approval_token,
                                     request_id, ahash, info)
            status = "success" if out["http_status"] == 200 else "approval_required"
            await self._record(identity, tenant, name, ahash, status, None, t0, info, request_id)
            return out
        except GatewayError as exc:
            await self._record(identity, tenant, name, ahash,
                               _STATUS_BY_CODE.get(exc.code, "error"), exc.code, t0, info,
                               request_id, reason=exc.message)
            raise

    async def _invoke(self, identity, tenant, name, arguments, approval_token, request_id,
                      ahash, info) -> dict:
        d = self.engine.check_permission(identity, "tools:invoke")
        if not d.allowed:
            raise GatewayError("permission_denied", "Permission 'tools:invoke' required")
        rec = await self.repo.get(tenant, name)
        if rec is None:
            raise GatewayError("not_found", f"Tool '{name}' not found")
        ok, why = caller_allowed(identity, rec)
        if not ok:
            raise GatewayError("permission_denied", f"Tool '{name}': {why}")
        if not isinstance(arguments, dict):
            raise GatewayError("invalid_request", "arguments must be a JSON object")
        errs = validate(arguments, rec["input_schema"] or {})
        if errs:
            raise GatewayError("invalid_request",
                               "Invalid tool arguments: " + "; ".join(errs[:5]))
        rl = await self.limiter.hit("tool", f"{tenant}:{name}", rec["rate_limit_per_min"])
        if not rl.allowed:
            raise GatewayError("rate_limit_exceeded", f"Rate limit for tool '{name}' exceeded",
                               headers={"Retry-After": str(rl.reset_s), **rl.headers()})
        if rec["requires_approval"]:
            pending = await self._check_approval(identity, tenant, name, ahash, approval_token)
            if pending is not None:
                return {"http_status": 202, "body": pending}
        # F5 limits (pauses, consumer breaker, call quotas, spend, concurrency) like chat
        from ..limits import get_enforcer
        from ..limits.enforcer import LightCtx
        lim = get_enforcer(self.app.state)
        lctx = LightCtx(identity, new_id("tcall"), f"tool:{name}")
        await lim.enforce_pre(lctx, 0)
        status = "ok"
        try:
            started = time.perf_counter()
            output = await self._execute(rec, arguments, tenant, identity)
        except GatewayError as exc:
            status = exc.code
            raise
        except BaseException:
            status = "error"
            raise
        finally:
            await lim.record_post(lctx, None, 0.0, status)
        output, counts = await self._redact(tenant, output)
        output, truncated, size = self._cap(output)
        info["pii"], info["bytes"] = counts, size
        return {"http_status": 200, "body": {
            "status": "ok", "tool": name, "output": output, "truncated": truncated,
            "pii_redactions": counts,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "request_id": request_id}}

    # ------------------------------------------------------------ approvals
    async def _check_approval(self, identity, tenant, name, ahash, token) -> dict | None:
        now = datetime.now(UTC)
        if token:
            ap = await self.repo.find_approval_by_token(tenant, _tok_hash(token))
            if (ap is None or ap["status"] != "approved" or ap["tool_name"] != name
                    or ap["args_hash"] != ahash or ap["requested_by"] != identity.subject
                    or ap["expires_at"] <= now
                    or not await self.repo.transition_approval(
                        tenant, ap["id"], "approved", status="consumed")):
                raise GatewayError("approval_invalid",
                                   "Approval token is invalid, expired, used, or does not "
                                   "match this tool call")
            return None
        ap = await self.repo.find_open_approval(tenant, name, ahash, identity.subject, now)
        if ap is None:
            ap = {"id": new_id("apr"), "tenant_id": tenant, "tool_name": name,
                  "args_hash": ahash, "requested_by": identity.subject,
                  "application_id": identity.application_id, "status": "pending",
                  "token_hash": None, "approved_by": None, "created_at": now,
                  "expires_at": now + timedelta(seconds=APPROVAL_PENDING_TTL_S)}
            await self.repo.create_approval(ap)
        return {"status": "approval_required", "approval_id": ap["id"], "tool": name,
                "args_hash": ahash, "expires_at": ap["expires_at"].isoformat(),
                "message": "A user with tools:approve must approve this call, then retry "
                           "with the returned approval_token."}

    async def _lineage(self, tenant: str, subject: str | None) -> list[str]:
        """subject plus the chain of principals that minted its API key (bounded)."""
        chain = [subject] if subject else []
        for _ in range(5):
            if not subject or not subject.startswith("apikey:"):
                break
            rec = await self.store.api_keys.get(subject.split(":", 1)[1], tenant)
            subject = getattr(rec, "created_by", None) if rec else None
            if not subject:
                break
            chain.append(subject)
        return chain

    async def _same_principal(self, tenant: str, requester: str, approver: Identity) -> bool:
        """Four-eyes per person, not per credential: same subject, or one key lies in the
        other's minting chain (a tenant_admin cannot approve via a second key they created)."""
        if requester == approver.subject or (approver.user_id and requester == approver.user_id):
            return True
        mine = await self._lineage(tenant, approver.subject)
        theirs = await self._lineage(tenant, requester)
        return requester in mine or approver.subject in theirs

    async def decide(self, identity: Identity, approval_id: str, approve: bool,
                     request_id: str | None) -> dict:
        tenant = identity.effective_tenant_id
        ap = await self.repo.get_approval(tenant, approval_id)
        now = datetime.now(UTC)
        if ap is None:
            raise GatewayError("not_found", "Approval not found")
        if ap["status"] != "pending" or ap["expires_at"] <= now:
            raise GatewayError("approval_invalid", "Approval is not pending or has expired")
        if await self._same_principal(tenant, ap["requested_by"], identity):
            await audit(self.store, identity, "tools:approve", f"approval:{approval_id}",
                        Decision(False, "requester cannot approve own call"), request_id)
            raise GatewayError("permission_denied", "Requester cannot approve their own call")
        if not approve:
            await self.repo.transition_approval(tenant, approval_id, "pending",
                                                status="denied", approved_by=identity.subject)
            await audit(self.store, identity, "tools:deny", f"approval:{approval_id}",
                        "allow", request_id)
            return {"approval_id": approval_id, "status": "denied"}
        token = "tat_" + secrets.token_urlsafe(32)
        exp = now + timedelta(seconds=APPROVAL_TOKEN_TTL_S)
        if not await self.repo.transition_approval(
                tenant, approval_id, "pending", status="approved",
                token_hash=_tok_hash(token), approved_by=identity.subject, expires_at=exp):
            raise GatewayError("approval_invalid", "Approval is not pending")
        await audit(self.store, identity, "tools:approve",
                    f"approval:{approval_id}:{ap['tool_name']}:{ap['args_hash'][:12]}",
                    "allow", request_id)
        return {"approval_id": approval_id, "status": "approved", "approval_token": token,
                "expires_at": exp.isoformat(), "tool": ap["tool_name"],
                "args_hash": ap["args_hash"]}

    # ------------------------------------------------------------ execution
    async def _execute(self, rec: dict, args: dict, tenant: str, identity: Identity) -> Any:
        cfg = rec["config"] or {}
        timeout = min(float(cfg.get("timeout_s", DEFAULT_TIMEOUT_S)), MAX_TIMEOUT_S)
        try:
            return await asyncio.wait_for(self._run(rec, args, tenant, identity, timeout),
                                          timeout)
        except TimeoutError:
            raise GatewayError("tool_timeout", f"Tool '{rec['name']}' timed out") from None
        except GatewayError:
            raise
        except ValueError as exc:  # builtin input/data errors (safe, authored messages)
            raise GatewayError("tool_error", str(exc)) from None
        except Exception:  # noqa: BLE001 - never leak internals
            raise GatewayError("tool_error", f"Tool '{rec['name']}' failed") from None

    async def _run(self, rec, args, tenant, identity, timeout) -> Any:
        cfg = rec["config"] or {}
        if rec["kind"] == "builtin":
            impl = builtin.IMPLS[cfg.get("impl", rec["name"])]
            return await impl(args, builtin.ToolCtx(tenant, identity.application_id, self.app))
        return await self._run_http(rec, args, cfg, timeout, tenant)

    async def _run_http(self, rec, args, cfg, timeout, tenant) -> Any:
        used: set[str] = set()

        def sub(m: re.Match) -> str:
            key = m.group(1)
            if key not in args:
                raise ValueError(f"missing url parameter '{key}'")
            used.add(key)
            return quote(str(args[key]), safe="")

        url = re.sub(r"\{([a-z_][a-z0-9_]*)\}", sub, cfg["url"])
        check_secret_binding(tenant, cfg)
        await ssrf.check_url(url, cfg.get("allowed_hosts"))
        headers: dict[str, str] = {"Accept": "application/json"}
        for hname, spec in (cfg.get("headers") or {}).items():
            if isinstance(spec, dict):
                val = os.environ.get(spec["env"])
                if val is None:
                    raise GatewayError("tool_error", "Tool secret is not configured")
                headers[hname] = f"{spec.get('prefix', '')}{val}"
            else:
                headers[hname] = spec
        rest = {k: v for k, v in args.items() if k not in used}
        if rec["kind"] == "mcp_http":
            method, kw = "POST", {"json": {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": cfg.get("remote_name", rec["name"]), "arguments": args}}}
        elif cfg.get("method", "GET").upper() == "GET":
            method, kw = "GET", {"params": rest}
        else:
            method, kw = "POST", {"json": rest}
        async with self.http.stream(method, url, headers=headers, timeout=timeout,
                                    follow_redirects=False, **kw) as resp:
            if 300 <= resp.status_code < 400:
                raise GatewayError("tool_error", "Upstream redirect refused")
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_UPSTREAM_BYTES:
                    raise GatewayError("tool_error", "Upstream response too large")
            if resp.status_code >= 400:
                raise GatewayError("tool_error", f"Upstream returned HTTP {resp.status_code}")
        try:
            data = json.loads(bytes(buf))
        except ValueError:
            data = bytes(buf).decode("utf-8", "replace")
        if rec["kind"] == "mcp_http":
            if not isinstance(data, dict) or "error" in data:
                raise GatewayError("tool_error", "Remote MCP server returned an error")
            res = data.get("result") or {}
            if res.get("isError"):
                raise GatewayError("tool_error", "Remote MCP tool reported an error")
            return {"content": [c.get("text", "") for c in res.get("content", [])
                                if isinstance(c, dict)]}
        return data

    # ------------------------------------------------------------ output handling
    async def _redact(self, tenant: str, output: Any) -> tuple[Any, dict[str, int]]:
        guard = await self.store.guardrails.get(tenant)
        enabled = True if guard is None else (guard.output_pii_redaction
                                               and guard.pii_mode != "off")
        if not enabled:
            return output, {}
        counts: dict[str, int] = {}
        out = _walk_redact(output, getattr(guard, "pii_types", None), {}, counts)
        return out, counts

    @staticmethod
    def _cap(output: Any) -> tuple[Any, bool, int]:
        text = json.dumps(output, default=str)
        size = len(text.encode())
        if size <= MAX_OUTPUT_BYTES:
            return output, False, size
        return {"truncated": True, "preview": text[:MAX_OUTPUT_BYTES]}, True, size

    # ------------------------------------------------------------ audit / usage
    async def _record(self, identity, tenant, name, ahash, status, code, t0, info, request_id,
                      reason: str = "") -> None:
        latency = int((time.perf_counter() - t0) * 1000)
        allowed = status in ("success", "approval_required", "error")
        detail = f"status={status} args_hash={ahash[:16]} latency_ms={latency}"
        if reason and not allowed:
            detail = f"{reason}; {detail}"
        try:
            await audit(self.store, identity, "tools:invoke", f"tool:{name}",
                        Decision(allowed, detail), request_id)
            await self.repo.log_invocation({
                "id": new_id("tinv"), "created_at": datetime.now(UTC), "tenant_id": tenant,
                "application_id": identity.application_id, "subject": identity.subject,
                "tool_name": name, "args_hash": ahash, "status": status, "error_code": code,
                "latency_ms": latency, "output_bytes": info.get("bytes", 0),
                "pii_redactions": info.get("pii", {}), "request_id": request_id})
        except Exception:  # noqa: BLE001 - never fail the call because logging failed
            import logging
            logging.getLogger("gateway").exception("tool audit write failed")
