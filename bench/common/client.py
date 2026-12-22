"""Admin/provisioning client (sync) and closed-loop async load generator."""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field

import httpx

# Prices used by every bench model (USD per 1k tokens); also the ground truth for E8.
PRICE_PRIMARY = (0.0005, 0.0015)
PRICE_SECONDARY = (0.0002, 0.0004)


class Admin:
    def __init__(self, base_url: str, user: str, password: str) -> None:
        self.base = base_url.rstrip("/")
        self.http = httpx.Client(base_url=self.base, timeout=30.0)
        r = self.http.post("/auth/token", json={"username": user, "password": password})
        r.raise_for_status()
        self.token = r.json()["access_token"]
        self.h = {"Authorization": f"Bearer {self.token}"}

    def close(self) -> None:
        self.http.close()

    def req(self, method: str, path: str, json_body=None, headers=None, params=None) -> httpx.Response:
        return self.http.request(method, path, json=json_body, params=params,
                                 headers={**self.h, **(headers or {})})

    def ok(self, method: str, path: str, json_body=None, **kw) -> dict:
        r = self.req(method, path, json_body, **kw)
        if r.status_code >= 300:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    # ---- registry
    def model(self, alias: str, provider: str, model_id: str, price=PRICE_PRIMARY, **kw) -> dict:
        body = {"alias": alias, "provider": provider, "model_id": model_id, "context_window": 128000,
                "max_output_tokens": 4096, "capabilities": {"text": True, "streaming": True,
                                                              "tools": True, "json_mode": True},
                "input_cost_per_1k": price[0], "output_cost_per_1k": price[1], **kw}
        return self.ok("PUT", f"/admin/models/{alias}", body)

    def route(self, alias: str, targets: list[str], strategy: str = "priority", **kw) -> dict:
        return self.ok("PUT", f"/admin/routes/{alias}", {"alias": alias, "targets": targets,
                                                           "strategy": strategy, **kw})

    def standard_models(self) -> None:
        self.model("bm-primary", "openai", "fake-primary", PRICE_PRIMARY)
        self.model("bm-secondary", "ollama", "fake-secondary", PRICE_SECONDARY)
        self.route("bm-route", ["bm-primary", "bm-secondary"])

    # ---- tenancy
    def tenant(self, tid: str, *, pii_mode="redact", injection=True, output_redaction=True,
               moderation: dict | None = None, blocked_terms=None, rpm: int | None = 100_000_000,
               daily_tokens: int | None = None, apps=("app",), key_roles=("app",)) -> dict:
        self.ok("POST", "/admin/tenants", {"id": tid, "name": tid})
        g = {"pii_mode": pii_mode, "injection_detection": injection,
             "output_pii_redaction": output_redaction, "blocked_terms": blocked_terms or [],
             "moderation": moderation or {"enabled": False}}
        self.ok("PUT", f"/admin/tenants/{tid}/guardrails", g)
        if rpm is not None:
            body = {"tenant_id": tid, "model_alias": "*", "rpm_limit": rpm}
            if daily_tokens:
                body["daily_token_budget"] = daily_tokens
            self.ok("POST", "/admin/policies", body)
        out = {"tenant": tid, "apps": {}}
        for a in apps:
            aid = f"{tid}-{a}"
            self.ok("POST", f"/admin/tenants/{tid}/applications", {"id": aid, "name": aid})
            k = self.ok("POST", "/admin/api-keys", {"name": f"{aid}-key", "application_id": aid,
                                                    "tenant_id": tid, "roles": list(key_roles)})
            out["apps"][aid] = {"key": k["secret"], "key_id": k["key"]["id"], "app": aid}
        return out

    def limit_policy(self, tenant_id: str, scope: str = "tenant", scope_id: str | None = None,
                     **fields) -> dict:
        return self.ok("POST", "/admin/limits/policies",
                       {"tenant_id": tenant_id, "scope": scope, "scope_id": scope_id or
                        (tenant_id if scope == "tenant" else None), **fields})

    def log_detail(self, request_id: str, tenant_id: str | None = None) -> dict | None:
        r = self.req("GET", f"/admin/logs/{request_id}", params={"tenant_id": tenant_id} if tenant_id else None)
        return r.json() if r.status_code == 200 else None


def key_headers(secret: str, extra: dict | None = None) -> dict:
    return {"X-API-Key": secret, "Content-Type": "application/json", **(extra or {})}


# --------------------------------------------------------------------------- prompts
_WORDS = ("report quarterly customer account invoice shipment meeting summary roadmap analysis review "
          "budget forecast schedule support ticket release deploy metric latency capacity policy "
          "contract vendor renewal pricing feature design draft update status").split()


def make_prompt(i: int, words: int = 48, pii: bool = True, seed: int = 7) -> str:
    r = random.Random(seed * 1_000_003 + i)
    body = " ".join(r.choice(_WORDS) for _ in range(words))
    tail = (f" Contact jane.doe{i}@example.test or call 415-555-{1000 + i % 9000:04d} about it." if pii else "")
    return f"REQ-{i} Please summarise: {body}.{tail}"


def chat_body(model: str, i: int, *, stream=False, max_tokens=64, pii=True, words=48, **extra) -> bytes:
    b = {"model": model, "messages": [{"role": "user", "content": make_prompt(i, words, pii)}],
         "max_tokens": max_tokens, **extra}
    if stream:
        b["stream"] = True
        b["stream_options"] = {"include_usage": True}
    return json.dumps(b).encode()


# --------------------------------------------------------------------------- load generator
@dataclass
class Res:
    i: int
    lat_ms: float
    status: int
    rid: str | None = None
    hdr: dict = field(default_factory=dict)
    body: dict | None = None
    t0: float = 0.0  # perf_counter at send


async def run_load(url: str, headers: dict, body_fn, n: int, concurrency: int, *, parse: bool = False,
                   keep_headers: tuple = ("x-request-id",), timeout: float = 120.0, start_index: int = 0,
                   client: httpx.AsyncClient | None = None, rate: float | None = None) -> list[Res]:
    """Closed-loop: `concurrency` workers pull request indices. rate (req/s) => open-loop pacing."""
    own = client is None
    client = client or httpx.AsyncClient(
        timeout=timeout, limits=httpx.Limits(max_connections=concurrency + 8,
                                             max_keepalive_connections=concurrency + 8))
    out: list[Res | None] = [None] * n
    q: asyncio.Queue = asyncio.Queue()
    for k in range(n):
        q.put_nowait(k)
    t_start = time.perf_counter()

    async def worker() -> None:
        while True:
            try:
                k = q.get_nowait()
            except asyncio.QueueEmpty:
                return
            if rate:
                delay = t_start + k / rate - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
            i = start_index + k
            t0 = time.perf_counter()
            try:
                r = await client.post(url, content=body_fn(i), headers=headers)
                lat = (time.perf_counter() - t0) * 1000
                hd = {h: r.headers.get(h) for h in keep_headers}
                body = None
                if parse:
                    try:
                        body = r.json()
                    except Exception:  # noqa: BLE001
                        body = None
                out[k] = Res(i, lat, r.status_code, hd.get("x-request-id"), hd, body, t0)
            except Exception as e:  # noqa: BLE001
                out[k] = Res(i, (time.perf_counter() - t0) * 1000, -1, None, {"err": type(e).__name__}, None, t0)

    try:
        await asyncio.gather(*[worker() for _ in range(min(concurrency, n))])
    finally:
        if own:
            await client.aclose()
    return [o for o in out if o is not None]


async def stream_once(client: httpx.AsyncClient, url: str, headers: dict, body: bytes) -> dict:
    """One streaming request; returns timing of content chunks (ms relative to send)."""
    t0 = time.perf_counter()
    first = None
    stamps: list[float] = []
    text = []
    status = 0
    gw = None
    usage = None
    async with client.stream("POST", url, content=body, headers=headers) as r:
        status = r.status_code
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            d = line[5:].strip()
            if d == "[DONE]":
                break
            try:
                j = json.loads(d)
            except ValueError:
                continue
            if j.get("gateway"):
                gw = j["gateway"]
            if j.get("usage"):
                usage = j["usage"]
            ch = (j.get("choices") or [{}])
            delta = (ch[0].get("delta") or {}) if ch else {}
            c = delta.get("content")
            if c:
                now = (time.perf_counter() - t0) * 1000
                if first is None:
                    first = now
                stamps.append(now)
                text.append(c)
    return {"status": status, "ttft_ms": first, "stamps": stamps, "total_ms": (time.perf_counter() - t0) * 1000,
            "text": "".join(text), "gateway": gw, "usage": usage}


def aio(coro):
    return asyncio.run(coro)
