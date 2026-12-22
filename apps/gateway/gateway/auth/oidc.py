"""OIDC bearer verification via JWKS (RS256/ES256 only)."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt

from ..authz.permissions import ROLE_PERMISSIONS
from ..config import Settings
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity

ALGS = ["RS256", "ES256"]
JWKS_TTL_S = 600
TIMEOUT_S = 3.0
JWKS_REFETCH_MIN_S = 60  # at most one JWKS re-fetch per window, whatever kids are presented
NEG_KID_TTL_S = 60
_NEG_CACHE_MAX = 1024


class OIDCVerifier:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http = http
        self._jwks: dict[str, Any] | None = None
        self._fetched = 0.0
        self._unknown_kids: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.settings.oidc_issuer)

    def _jwks_url(self) -> str:
        s = self.settings
        return s.oidc_jwks_url or s.oidc_issuer.rstrip("/") + "/.well-known/jwks.json"

    async def _fetch(self, force: bool = False) -> dict[str, Any]:
        if not force and self._jwks and time.monotonic() - self._fetched < JWKS_TTL_S:
            return self._jwks
        try:
            if self._http is not None:
                r = await self._http.get(self._jwks_url(), timeout=TIMEOUT_S)
            else:
                async with httpx.AsyncClient(timeout=TIMEOUT_S) as c:
                    r = await c.get(self._jwks_url())
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise GatewayError("invalid_token", "Unable to fetch signing keys") from e
        self._jwks, self._fetched = data, time.monotonic()
        return data

    @staticmethod
    def _find(jwks: dict[str, Any], kid: str | None):
        keys = jwks.get("keys", [])
        for k in keys:
            if (kid is None and len(keys) == 1) or k.get("kid") == kid:
                return jwt.PyJWK.from_dict(k).key
        return None

    async def _signing_key(self, kid: str | None):
        key = self._find(await self._fetch(False), kid)
        if key is not None:
            return key
        now = time.monotonic()
        neg_key = kid or ""
        if self._unknown_kids.get(neg_key, 0.0) > now:
            raise GatewayError("invalid_token", "Unknown signing key")
        # Possible key rotation: re-fetch, but never more than once per window so a flood
        # of random kids cannot turn the gateway into a JWKS-endpoint amplifier.
        if now - self._fetched >= JWKS_REFETCH_MIN_S:
            key = self._find(await self._fetch(True), kid)
            if key is not None:
                return key
        if len(self._unknown_kids) >= _NEG_CACHE_MAX:
            self._unknown_kids = {k: v for k, v in self._unknown_kids.items() if v > now}
            if len(self._unknown_kids) >= _NEG_CACHE_MAX:
                self._unknown_kids.clear()
        self._unknown_kids[neg_key] = now + NEG_KID_TTL_S
        raise GatewayError("invalid_token", "Unknown signing key")

    async def verify(self, token: str) -> Identity:
        s = self.settings
        if not self.enabled:
            raise GatewayError("invalid_token", "Invalid or expired token")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGS:
                raise GatewayError("invalid_token", "Unsupported token algorithm")
            key = await self._signing_key(header.get("kid"))
            opts: dict[str, Any] = {"require": ["exp", "iss", "sub"]}
            claims = jwt.decode(
                token, key, algorithms=ALGS, issuer=s.oidc_issuer,
                audience=s.oidc_audience, options={**opts, "verify_aud": True},
            )
        except GatewayError:
            raise
        except (jwt.PyJWTError, json.JSONDecodeError, ValueError, KeyError) as e:
            raise GatewayError("invalid_token", "Invalid or expired token") from e
        tenant = claims.get(s.oidc_tenant_claim)
        if not tenant or not isinstance(tenant, str):
            raise GatewayError("invalid_token", "Token missing tenant claim")
        roles = claims.get(s.oidc_roles_claim) or []
        if isinstance(roles, str):
            roles = roles.split()
        if not isinstance(roles, list):
            roles = []
        # Only roles the operator explicitly allows may come from the IdP; platform_admin
        # is excluded by default so a mis-scoped IdP cannot mint platform administrators.
        allowed = s.oidc_allowed_role_set & set(ROLE_PERMISSIONS)
        mapped = frozenset(str(r) for r in roles if str(r) in allowed)
        return Identity(
            subject=str(claims["sub"]), user_id=str(claims["sub"]), tenant_id=tenant,
            application_id=claims.get("application_id"),
            roles=mapped, auth_method="oidc",
        )
