"""App factory."""
from __future__ import annotations

import logging
import re
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__
from .config import Settings, get_settings
from .contracts.errors import GatewayError
from .core.ids import request_id as new_request_id
from .core.logging import configure_logging, log_event
from .core.request_ctx import client_request_id_var
from .deps import ensure_ready, init_state, require_ready, shutdown
from .routers import admin, auth, extras, health, openai_compat, simple_chat

log = logging.getLogger("gateway")
access_log = logging.getLogger("gateway.access")

API_PREFIX = "/api/index"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_HTTP_STATUS_CODES = {401: "missing_credentials", 403: "permission_denied", 404: "not_found"}


def strip_prefix(path: str) -> str | None:
    """Return the path without the Vercel rewrite prefix, or None if it does not apply."""
    if path == API_PREFIX:
        return "/"
    if path.startswith(API_PREFIX + "/"):
        return path[len(API_PREFIX):]
    return None


class RequestContextMiddleware:
    """Pure ASGI: strips the /api/index prefix, assigns a request id, adds X-Request-ID."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        new_path = strip_prefix(scope.get("path", ""))
        if new_path is not None:
            scope["path"] = new_path
            raw = scope.get("raw_path")
            if raw:
                prefix = API_PREFIX.encode()
                if raw == prefix or raw.startswith(prefix + b"/") or raw.startswith(prefix + b"?"):
                    scope["raw_path"] = raw[len(prefix):] or b"/"

        # The internal request id is ALWAYS server-generated (it is the request_logs primary
        # key, so a client must not be able to choose or collide it). A valid client-sent
        # X-Request-ID is kept separately and echoed as X-Client-Request-ID.
        client_rid = None
        for k, v in scope.get("headers", []):
            if k == b"x-request-id":
                cand = v.decode("latin-1")
                if _REQUEST_ID_RE.match(cand):
                    client_rid = cand
                break
        rid = new_request_id()
        state = scope.setdefault("state", {})
        state["request_id"] = rid
        state["client_request_id"] = client_rid
        client_request_id_var.set(client_rid)

        t0 = time.monotonic()
        status_holder = {"status": 0}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message.get("status", 0)
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in (b"x-request-id", b"x-client-request-id")]
                headers.append((b"x-request-id", rid.encode()))
                if client_rid:
                    headers.append((b"x-client-request-id", client_rid.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # Metadata only: never headers, bodies or credentials.
            log_event(access_log, "http.request", request_id=rid, method=scope.get("method"),
                      path=scope.get("path"), status=status_holder["status"],
                      duration_ms=int((time.monotonic() - t0) * 1000))


class BodyLimitMiddleware:
    """Pure ASGI request-size cap: Content-Length is checked up front and streamed bytes
    are counted, so chunked uploads cannot bypass it. Over the cap -> 413 error envelope."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for k, v in scope.get("headers", []):
            if k == b"content-length":
                try:
                    declared = int(v)
                except ValueError:
                    declared = 0
                if declared > self.max_bytes:
                    await self._reject(scope, send)
                    return
                break

        seen = 0
        exceeded = False

        async def counting_receive() -> Message:
            nonlocal seen, exceeded
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    exceeded = True
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            # FastAPI turns a failed body read into its own 400; once the cap was hit,
            # whatever the app tries to answer is swallowed and replaced by the 413.
            if not exceeded:
                await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            pass
        if exceeded:
            await self._reject(scope, send)

    async def _reject(self, scope: Scope, send: Send) -> None:
        rid = scope.get("state", {}).get("request_id")
        err = GatewayError(
            "invalid_request", f"Request body exceeds {self.max_bytes} bytes", status=413)
        resp = JSONResponse(err.envelope(rid), status_code=413,
                            headers={"Connection": "close"})
        await resp(scope, _noop_receive, send)


class _BodyTooLarge(Exception):
    pass


async def _noop_receive() -> Message:
    return {"type": "http.disconnect"}


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", None) or new_request_id()


def _error_response(err: GatewayError, rid: str) -> JSONResponse:
    headers = {**err.headers, "X-Request-ID": rid}
    return JSONResponse(err.envelope(rid), status_code=err.status, headers=headers)


def create_app(
    settings: Settings | None = None, *, kv=None, store=None, http: httpx.AsyncClient | None = None,
    providers=None, services: dict | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ensure_ready(app)
        from .ha.drain import install_drain_handler
        install_drain_handler(app)
        try:
            yield
        finally:
            await shutdown(app)

    docs = settings.docs_enabled
    app = FastAPI(
        title="LLM Gateway", version=__version__, lifespan=lifespan,
        docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None)
    if settings.mock_fallback_implicit_in_production:
        log.warning(
            "production with no provider API keys and MOCK_FALLBACK unset: requests are "
            "answered by the mock provider. Set provider keys or MOCK_FALLBACK explicitly.")
    init_state(app, settings, kv=kv, store=store, http=http, providers=providers,
               services=services)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID", "X-Client-Request-ID"],
        )
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(GatewayError)
    async def _gateway_error(request: Request, exc: GatewayError):
        return _error_response(exc, _rid(request))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        code = _HTTP_STATUS_CODES.get(exc.status_code, "invalid_request")
        msg = exc.detail if isinstance(exc.detail, str) and exc.detail else code.replace("_", " ")
        err = GatewayError(code, msg, status=exc.status_code,
                           headers=dict(exc.headers or {}))
        return _error_response(err, _rid(request))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        errs = exc.errors()
        first = errs[0] if errs else {}
        loc = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        msg = f"{loc}: {first.get('msg', 'invalid request')}" if loc else "invalid request"
        return _error_response(GatewayError("invalid_request", msg), _rid(request))

    @app.exception_handler(DBAPIError)
    async def _storage_unavailable(request: Request, exc: DBAPIError):
        # UC69: a database outage fails CLOSED with a retryable 503, not an opaque 500.
        log.error("storage unavailable request_id=%s: %s", _rid(request), type(exc).__name__)
        err = GatewayError("internal_error", "Storage temporarily unavailable",
                           status=503, headers={"Retry-After": "5"})
        return _error_response(err, _rid(request))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error request_id=%s", _rid(request))
        err = GatewayError("internal_error", "Internal server error")
        return _error_response(err, _rid(request))

    app.include_router(health.router)
    app.include_router(auth.router, dependencies=[Depends(require_ready)])
    app.include_router(openai_compat.router)
    app.include_router(simple_chat.router)
    app.include_router(admin.router)
    app.include_router(extras.router)
    return app


def __getattr__(name: str):
    # Lazy module-level `app`: no DB/network work at import; uvicorn gateway.main:app and
    # api/index.py use this. Storage is built lazily on lifespan/first request.
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)


_app: FastAPI | None = None
