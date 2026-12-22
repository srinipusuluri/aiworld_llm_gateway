"""Azure OpenAI adapter (UC57).

Deployment-based routing: the registry's ``model_id`` is the Azure *deployment name*.

    POST https://{resource}.openai.azure.com/openai/deployments/{deployment}/chat/completions
         ?api-version={version}                       (header ``api-key: <key>``)
    POST .../openai/deployments/{deployment}/embeddings?api-version=...

Same wire format as OpenAI chat (streaming SSE included), so payload/response handling is
inherited. The key is sent only in the ``api-key`` header and never logged or put into
errors. The resource name is validated (no URL injection / SSRF via tenant BYOK settings);
``AZURE_OPENAI_ENDPOINT`` (operator-only) overrides the host for private endpoints/tests.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from ..contracts.provider import ProviderBadRequest, ProviderRequest, ProviderUnavailable
from .base import post_json
from .embeddings import EmbedResult, estimate_text_tokens
from .openai_compat import OpenAICompatibleProvider

DEFAULT_API_VERSION = "2024-10-21"
_RESOURCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")


def valid_resource(name: str | None) -> bool:
    return bool(name and _RESOURCE.match(name))


class AzureOpenAIProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        *,
        api_key: Any = None,  # str | callable (lazy secret ref) | None
        resource: str | None = None,
        endpoint: str | None = None,
        api_version: str | None = None,
    ) -> None:
        if endpoint:
            base = endpoint.rstrip("/")
        elif valid_resource(resource):
            base = f"https://{resource}.openai.azure.com"
        else:
            base = ""
        super().__init__("azure_openai", base, "AZURE_OPENAI_API_KEY", http, api_key=api_key,
                         use_max_completion_tokens=True)
        self.api_version = api_version or DEFAULT_API_VERSION

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        key = self._key()
        if key:
            h["api-key"] = key
        return h

    def _deployment_url(self, deployment: str, op: str) -> str:
        if not deployment or deployment != deployment.strip():
            raise ProviderBadRequest(self.name, "azure deployment name is required")
        return (f"{self.base_url}/openai/deployments/{quote(deployment, safe='')}/{op}"
                f"?api-version={quote(self.api_version, safe='')}")

    def _chat_url(self, req: ProviderRequest) -> str:
        return self._deployment_url(req.model_id, "chat/completions")

    def build_payload(self, req: ProviderRequest, stream: bool) -> dict[str, Any]:
        p = super().build_payload(req, stream)
        p.pop("model", None)  # the deployment in the URL selects the model
        return p

    def make_embedder(self) -> AzureEmbedder:
        return AzureEmbedder(self)


class AzureEmbedder:
    def __init__(self, provider: AzureOpenAIProvider) -> None:
        self.p = provider
        self.name = provider.name

    async def embed(self, model_id, texts, dimensions, timeout_s) -> EmbedResult:
        self.p._require()
        payload: dict[str, Any] = {"input": texts, "encoding_format": "float"}
        if dimensions:
            payload["dimensions"] = dimensions
        data = await post_json(self.p._client(), self.name,
                               self.p._deployment_url(model_id, "embeddings"),
                               self.p._headers(), payload, timeout_s)
        rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
        vecs = [list(map(float, r.get("embedding") or [])) for r in rows]
        if len(vecs) != len(texts):
            raise ProviderUnavailable(self.name, "embedding count mismatch", 200)
        u = data.get("usage") or {}
        toks = int(u.get("prompt_tokens") or u.get("total_tokens")
                   or sum(estimate_text_tokens(t) for t in texts))
        return EmbedResult(vecs, toks)
