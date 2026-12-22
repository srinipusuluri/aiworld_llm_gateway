"""ProviderFactory: lazily builds adapters from settings. Mock substitution is the router's job.

Platform keys given as secret references (``env:``/``file:``/``vault:``/``awssm:``) are
resolved lazily per call through the TTL cache, so rotation needs no restart. A tenant BYOK
key (see ``gateway.security.byok``) takes precedence over the platform key for that request.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx

from ..contracts.provider import ProviderAdapter, ProviderNotConfigured
from ..secrets import SecretError, get_resolver, is_ref
from ..security.byok import BYOK_PROVIDERS, TenantKey, tenant_keys_var
from .anthropic import AnthropicProvider
from .azure_openai import AzureOpenAIProvider, valid_resource
from .bedrock import BedrockProvider
from .gemini import GeminiProvider
from .mock import MockProvider
from .openai_compat import OpenAICompatibleProvider

log = logging.getLogger("gateway.providers")

PROVIDER_NAMES = ["openai", "anthropic", "gemini", "mistral", "groq", "together", "ollama",
                  "bedrock", "azure_openai", "mock"]

_COMPAT = {
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY", "mistral_api_key"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "groq_api_key"),
    "together": ("https://api.together.xyz/v1", "TOGETHER_API_KEY", "together_api_key"),
}
_MAX_TENANT_ADAPTERS = 256


def _lazy(value: str | None) -> str | Callable[[], str | None] | None:
    """Literal -> as is; secret reference -> callable resolved (cached) at use time."""
    if not is_ref(value):
        return value

    def get() -> str | None:
        try:
            return get_resolver().resolve(value)  # type: ignore[arg-type]
        except SecretError as exc:
            log.warning("provider key reference unresolved (%s)", exc.code)
            return None
    return get


class ProviderFactory:
    def __init__(self, settings: Any, http: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http = http
        self._cache: dict[str, ProviderAdapter] = {}
        self._tenant_cache: dict[tuple[str, str, str], ProviderAdapter] = {}

    def _build(self, name: str, key: Any = None, extra: dict[str, Any] | None = None
               ) -> ProviderAdapter:
        """Build an adapter. ``key`` overrides the platform key (BYOK); ``extra`` carries
        non-secret tenant settings (Azure resource / api_version)."""
        s = self.settings
        byok = key is not None
        extra = extra or {}
        if name == "mock":
            return MockProvider()
        if name == "openai":
            return OpenAICompatibleProvider(
                "openai", s.openai_base_url, None if byok else "OPENAI_API_KEY", self.http,
                api_key=key if byok else _lazy(s.openai_api_key), use_max_completion_tokens=True,
            )
        if name in _COMPAT:
            base, env, attr = _COMPAT[name]
            return OpenAICompatibleProvider(
                name, base, None if byok else env, self.http,
                api_key=key if byok else _lazy(getattr(s, attr)))
        if name == "ollama":
            base = (s.ollama_base_url or "").rstrip("/")
            if base and not base.endswith("/v1"):
                base += "/v1"
            return OpenAICompatibleProvider("ollama", base, None, self.http, require_key=False)
        if name == "anthropic":
            return AnthropicProvider(self.http,
                                     api_key=key if byok else _lazy(s.anthropic_api_key))
        if name == "gemini":
            return GeminiProvider(self.http, api_key=key if byok else _lazy(s.gemini_api_key))
        if name == "azure_openai":
            resource = extra.get("resource") if byok else s.azure_openai_resource
            return AzureOpenAIProvider(
                self.http, api_key=key if byok else _lazy(s.azure_openai_api_key),
                resource=resource if valid_resource(resource) else None,
                # an operator endpoint override applies to platform keys only (no tenant SSRF)
                endpoint=None if byok else s.azure_openai_endpoint,
                api_version=extra.get("api_version") if byok and extra.get("api_version")
                else s.azure_openai_api_version)
        if name == "bedrock":
            return BedrockProvider(
                self.http, region=s.aws_region, access_key_id=s.aws_access_key_id,
                secret_access_key=s.aws_secret_access_key, session_token=s.aws_session_token,
                base_url=s.bedrock_base_url)
        raise ProviderNotConfigured(name, f"unknown provider '{name}'")

    def _adapter(self, name: str) -> ProviderAdapter:
        if name not in self._cache:
            self._cache[name] = self._build(name)
        return self._cache[name]

    def _tenant_adapter(self, name: str) -> ProviderAdapter | None:
        tk: TenantKey | None = (tenant_keys_var.get() or {}).get(name)
        if tk is None or name not in BYOK_PROVIDERS:
            return None
        ck = (tk.tenant_id, name, tk.fingerprint)
        ad = self._tenant_cache.get(ck)
        if ad is None:
            ad = self._build(name, key=tk.api_key, extra=tk.extra)
            if len(self._tenant_cache) >= _MAX_TENANT_ADAPTERS:
                self._tenant_cache.clear()
            self._tenant_cache[ck] = ad
        return ad

    def uses_tenant_key(self, name: str) -> bool:
        ad = self._tenant_adapter(name)
        return ad is not None and ad.is_configured()

    def get(self, name: str) -> ProviderAdapter:
        ad = self._tenant_adapter(name)
        if ad is not None and ad.is_configured():
            return ad
        adapter = self._adapter(name)
        if not adapter.is_configured():
            raise ProviderNotConfigured(name, f"provider '{name}' is not configured")
        return adapter

    def status(self) -> list[tuple[str, bool]]:
        return [(n, self._adapter(n).is_configured()) for n in PROVIDER_NAMES]
