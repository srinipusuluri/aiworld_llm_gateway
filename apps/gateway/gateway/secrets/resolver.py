"""Secret references resolved lazily with a TTL cache.

Reference grammar (anything else is a literal value and passes through unchanged):

    env:NAME                  process environment variable
    file:/abs/path            file contents (trailing newline stripped); Docker/K8s secrets
    vault:path#key            HashiCorp Vault KV v2 (``GET /v1/<mount>/data/<path>``)
    awssm:secret-id#key       AWS Secrets Manager GetSecretValue (SigV4, no boto3); ``#key``
                              selects a field of a JSON SecretString

Rules: resolved values are never logged, never put in exception messages and never returned
by admin endpoints. Every resolved value is registered with the redaction registry so
``redact`` / the log filter can scrub accidental leaks. ``invalidate`` forces re-fetch
(rotation); a failed refresh serves the last good value for a bounded grace window.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("gateway.secrets")

SCHEMES = ("env", "file", "vault", "awssm")
MIN_REDACT_LEN = 6
STALE_GRACE_FACTOR = 5


class SecretError(Exception):
    """Resolution failure. ``code`` is a stable machine reason; the message never holds
    a secret value."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def is_ref(value: object) -> bool:
    return isinstance(value, str) and value.partition(":")[0] in SCHEMES and ":" in value


def scheme_of(ref: str) -> str:
    return ref.partition(":")[0] if is_ref(ref) else "literal"


def mask_ref(ref: str) -> str:
    """Safe-to-display form: scheme + a short hint of the locator, never the value."""
    if not is_ref(ref):
        return "literal:***"
    scheme, _, loc = ref.partition(":")
    path, sep, key = loc.partition("#")
    if scheme == "file":
        return f"file:…/{Path(path).name[:3]}***"
    head = path[:3]
    return f"{scheme}:{head}***" + (f"#{key[:1]}***" if sep else "")


@dataclass
class SecretsConfig:
    ttl_s: float = 300.0
    vault_addr: str | None = None
    vault_token: str | None = None  # may itself be a ref (env:/file:)
    vault_mount: str = "secret"
    vault_namespace: str | None = None
    awssm_endpoint: str | None = None
    aws_region: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    file_allowed_dirs: tuple[str, ...] = ()  # empty = unrestricted (operator config only)
    timeout_s: float = 5.0

    @classmethod
    def from_settings(cls, s: Any) -> SecretsConfig:
        dirs = tuple(d.strip() for d in (getattr(s, "secrets_file_allowed_dirs", "") or "")
                     .split(",") if d.strip())
        return cls(
            ttl_s=float(getattr(s, "secrets_ttl_s", 300) or 300),
            vault_addr=getattr(s, "vault_addr", None),
            vault_token=getattr(s, "vault_token", None),
            vault_mount=getattr(s, "vault_mount", "secret") or "secret",
            vault_namespace=getattr(s, "vault_namespace", None),
            awssm_endpoint=getattr(s, "awssm_endpoint", None),
            aws_region=getattr(s, "aws_region", None),
            aws_access_key_id=getattr(s, "aws_access_key_id", None),
            aws_secret_access_key=getattr(s, "aws_secret_access_key", None),
            aws_session_token=getattr(s, "aws_session_token", None),
            file_allowed_dirs=dirs)


@dataclass
class _Entry:
    value: str
    fetched_at: float
    version: int = 1


@dataclass
class SecretResolver:
    config: SecretsConfig = field(default_factory=SecretsConfig)
    transport: httpx.BaseTransport | None = None  # tests inject MockTransport
    clock: Any = time.monotonic

    def __post_init__(self) -> None:
        self._cache: dict[str, _Entry] = {}
        self._versions: dict[str, int] = {}  # survives invalidate (rotation counter)
        self._known: dict[str, int] = {}  # value -> refcount-ish (for redaction)
        self._lock = threading.RLock()
        self.stats = {"hits": 0, "misses": 0, "errors": 0, "stale_served": 0}

    # ---- public API ------------------------------------------------------------------
    def resolve(self, value: str, *, _depth: int = 0) -> str:
        """Resolve a reference (cached). Literals are returned unchanged."""
        if not is_ref(value):
            return value
        now = self.clock()
        with self._lock:
            e = self._cache.get(value)
            if e and now - e.fetched_at < self.config.ttl_s:
                self.stats["hits"] += 1
                return e.value
        try:
            fresh = self._fetch(value)
        except SecretError:
            with self._lock:
                self.stats["errors"] += 1
                e = self._cache.get(value)
                if e and now - e.fetched_at < self.config.ttl_s * STALE_GRACE_FACTOR:
                    self.stats["stale_served"] += 1
                    log.warning("secret refresh failed; serving last good value (%s)",
                                mask_ref(value))
                    return e.value
            raise
        with self._lock:
            self.stats["misses"] += 1
            ver = self._versions[value] = self._versions.get(value, 0) + 1
            self._cache[value] = _Entry(fresh, now, ver)
            if len(fresh) >= MIN_REDACT_LEN:
                self._known[fresh] = 1
        return fresh

    async def aresolve(self, value: str) -> str:
        import asyncio
        if not is_ref(value):
            return value
        return await asyncio.to_thread(self.resolve, value)

    def invalidate(self, ref: str | None = None) -> int:
        """Drop cached value(s) so the next use re-fetches (rotation). Returns count."""
        with self._lock:
            if ref is None:
                n = len(self._cache)
                self._cache.clear()
                return n
            return 1 if self._cache.pop(ref, None) else 0

    def version(self, ref: str) -> int:
        return self._versions.get(ref, 0)

    def cache_info(self, ref: str) -> dict[str, Any]:
        e = self._cache.get(ref)
        if not e:
            return {"cached": False}
        return {"cached": True, "age_s": round(self.clock() - e.fetched_at, 1),
                "version": e.version}

    def test(self, ref: str) -> tuple[bool, str | None]:
        """Resolve and discard: (ok, error_code). Never returns the value."""
        try:
            self.resolve(ref)
            return True, None
        except SecretError as exc:
            return False, exc.code

    def redact(self, text: str) -> str:
        with self._lock:
            known = sorted(self._known, key=len, reverse=True)
        for v in known:
            if v in text:
                text = text.replace(v, "[REDACTED]")
        return text

    def register_secret(self, value: str | None) -> None:
        """Register a value for log redaction (e.g. a decrypted BYOK key)."""
        if value and len(value) >= MIN_REDACT_LEN:
            with self._lock:
                self._known[value] = 1

    # ---- backends --------------------------------------------------------------------
    def _fetch(self, ref: str) -> str:
        scheme, _, loc = ref.partition(":")
        if not loc:
            raise SecretError("invalid_reference")
        if scheme == "env":
            v = os.environ.get(loc)
            if v is None or v == "":
                raise SecretError("not_found")
            return v
        if scheme == "file":
            return self._file(loc)
        if scheme == "vault":
            return self._vault(loc)
        if scheme == "awssm":
            return self._awssm(loc)
        raise SecretError("invalid_reference")

    def _file(self, path: str) -> str:
        p = Path(path)
        if not p.is_absolute():
            raise SecretError("invalid_reference")
        if self.config.file_allowed_dirs:
            rp = p.resolve()
            if not any(rp.is_relative_to(Path(d).resolve()) for d in self.config.file_allowed_dirs):
                raise SecretError("file_not_allowed")
        try:
            v = p.read_text(encoding="utf-8").rstrip("\r\n")
        except FileNotFoundError:
            raise SecretError("not_found") from None
        except OSError:
            raise SecretError("read_error") from None
        if not v:
            raise SecretError("not_found")
        return v

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport, timeout=self.config.timeout_s)

    def _vault(self, loc: str) -> str:
        c = self.config
        path, _, key = loc.partition("#")
        if not c.vault_addr or not c.vault_token or not path:
            raise SecretError("backend_not_configured")
        token = self.resolve(c.vault_token)
        headers = {"X-Vault-Token": token}
        if c.vault_namespace:
            headers["X-Vault-Namespace"] = c.vault_namespace
        url = f"{c.vault_addr.rstrip('/')}/v1/{c.vault_mount.strip('/')}/data/{path.strip('/')}"
        try:
            with self._client() as cl:
                r = cl.get(url, headers=headers)
        except httpx.HTTPError:
            raise SecretError("backend_unreachable") from None
        if r.status_code == 404:
            raise SecretError("not_found")
        if r.status_code in (401, 403):
            raise SecretError("access_denied")
        if r.status_code >= 400:
            raise SecretError("backend_error")
        try:
            data = (r.json().get("data") or {}).get("data") or {}
        except ValueError:
            raise SecretError("backend_error") from None
        return _pick(data, key)

    def _awssm(self, loc: str) -> str:
        c = self.config
        sid, _, key = loc.partition("#")
        if not sid or not (c.aws_access_key_id and c.aws_secret_access_key):
            raise SecretError("backend_not_configured")
        region = c.aws_region or "us-east-1"
        host = c.awssm_endpoint or f"https://secretsmanager.{region}.amazonaws.com"
        url = host.rstrip("/") + "/"
        body = json.dumps({"SecretId": sid}).encode()
        from ..providers.aws_sigv4 import sign_request  # lazy: providers imports secrets

        headers = sign_request(
            "POST", url,
            {"Content-Type": "application/x-amz-json-1.1",
             "X-Amz-Target": "secretsmanager.GetSecretValue"},
            body, access_key=c.aws_access_key_id, secret_key=c.aws_secret_access_key,
            region=region, service="secretsmanager", session_token=c.aws_session_token)
        try:
            with self._client() as cl:
                r = cl.post(url, headers=headers, content=body)
        except httpx.HTTPError:
            raise SecretError("backend_unreachable") from None
        if r.status_code == 400 and "ResourceNotFound" in r.text:
            raise SecretError("not_found")
        if r.status_code in (401, 403):
            raise SecretError("access_denied")
        if r.status_code >= 400:
            raise SecretError("backend_error")
        try:
            s = r.json().get("SecretString")
        except ValueError:
            raise SecretError("backend_error") from None
        if not isinstance(s, str) or not s:
            raise SecretError("not_found")
        if not key:
            return s
        try:
            obj = json.loads(s)
        except ValueError:
            raise SecretError("not_json") from None
        return _pick(obj if isinstance(obj, dict) else {}, key)


def _pick(data: dict[str, Any], key: str) -> str:
    if not key:
        if len(data) == 1:
            v = next(iter(data.values()))
        else:
            raise SecretError("key_required")
    else:
        v = data.get(key)
    if v is None or v == "":
        raise SecretError("not_found")
    return str(v)


# ---- process default + log redaction ---------------------------------------------------
_default: SecretResolver | None = None
_dlock = threading.Lock()


def get_resolver() -> SecretResolver:
    global _default
    with _dlock:
        if _default is None:
            _default = SecretResolver()
        return _default


def set_resolver(r: SecretResolver | None) -> None:
    global _default
    with _dlock:
        _default = r


_installed = False


def install_log_redaction() -> None:
    """Wrap the LogRecord factory so any record containing a known secret value is scrubbed
    before it reaches a handler. Idempotent."""
    global _installed
    if _installed:
        return
    _installed = True
    prev = logging.getLogRecordFactory()

    def factory(*a, **kw):
        rec = prev(*a, **kw)
        try:
            r = get_resolver()
            if r._known:
                msg = rec.getMessage()
                red = r.redact(msg)
                if red != msg:
                    rec.msg, rec.args = red, None
        except Exception:  # noqa: BLE001 - logging must never break
            pass
        return rec

    logging.setLogRecordFactory(factory)
