"""Fake OpenAI-compatible upstream with configurable behaviour (own process).

Run:  python -m common.fake_upstream --port 8901
Each URL prefix ``/<name>/v1`` is an independent upstream instance with its own config, RNG
and counters (``primary``, ``secondary``, ...).  Control plane (not part of the OpenAI API):

  POST /_ctl/<name>    JSON merge into the config (see DEFAULTS)
  POST /_reset/<name>  reset counters (and optionally config) -> {"config": bool}
  GET  /_stats/<name>  counters (+ per-request usage records when ?records=1)

Config keys: latency_ms, jitter_ms (uniform 0..jitter added), fail_p, fail_status, hang_p, hang_s
(timeout behaviour: sleeps hang_s then answers), out_tokens (int), usage_mode ("report"|"omit"),
stream_chunk_chars, stream_chunk_delay_ms, content (fixed completion text), seed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

DEFAULTS = {
    "latency_ms": 0.0, "jitter_ms": 0.0, "fail_p": 0.0, "fail_status": 503,
    "hang_p": 0.0, "hang_s": 30.0, "out_tokens": 32, "usage_mode": "report",
    "stream_chunk_chars": 4, "stream_chunk_delay_ms": 0.0, "content": None, "seed": 1234,
}
_TAG = re.compile(r"REQ-([A-Za-z0-9_]+)")


class State:
    def __init__(self) -> None:
        self.cfg = dict(DEFAULTS)
        self.reset_counters()
        self.rng = random.Random(self.cfg["seed"])

    def reset_counters(self) -> None:
        self.requests = 0
        self.failed = 0
        self.hung = 0
        self.inflight = 0
        self.max_inflight = 0
        self.records: list[dict] = []
        self.first_ts: float | None = None
        self.stream_requests = 0


STATES: dict[str, State] = {}


def st(name: str) -> State:
    if name not in STATES:
        STATES[name] = State()
    return STATES[name]


def _text_of(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return ""


def prompt_tokens(messages: list[dict]) -> int:
    """Synthetic 'tokenizer': 1.3 tokens per word + 4 per message (deliberately NOT chars/4)."""
    words = sum(len(_text_of(m).split()) for m in messages)
    return math.ceil(1.3 * words) + 4 * len(messages)


def make_content(n_tokens: int, fixed: str | None) -> str:
    if fixed is not None:
        return fixed
    return " ".join(["tok"] * max(1, n_tokens)) if n_tokens else ""


async def chat(request: Request):
    name = request.path_params["name"]
    s = st(name)
    cfg = s.cfg
    body = await request.json()
    messages = body.get("messages") or []
    stream = bool(body.get("stream"))
    s.requests += 1
    s.stream_requests += stream
    s.first_ts = s.first_ts or time.time()
    s.inflight += 1
    s.max_inflight = max(s.max_inflight, s.inflight)
    try:
        r = s.rng.random()
        r2 = s.rng.random()
        jitter = s.rng.random() * cfg["jitter_ms"]
        if r < cfg["hang_p"]:
            s.hung += 1
            await asyncio.sleep(cfg["hang_s"])
        elif r2 < cfg["fail_p"]:
            s.failed += 1
            return JSONResponse({"error": {"message": "injected failure", "type": "server_error"}},
                                status_code=int(cfg["fail_status"]))
        await asyncio.sleep((cfg["latency_ms"] + jitter) / 1000)
        pt = prompt_tokens(messages)
        ct = int(cfg["out_tokens"])
        cap = body.get("max_completion_tokens") or body.get("max_tokens")
        if cap and cfg["content"] is None:
            ct = min(ct, int(cap))  # honour max tokens (lets experiments vary output length per request)
        text = make_content(ct, cfg["content"])
        if cfg["content"] is not None:
            ct = max(1, math.ceil(len(text) / 4))
        last = _text_of(messages[-1]) if messages else ""
        m = _TAG.search(last)
        rec = {"tag": m.group(1) if m else None, "prompt_tokens": pt, "completion_tokens": ct,
               "stream": stream, "usage_reported": cfg["usage_mode"] == "report", "model": body.get("model")}
        if len(s.records) < 200_000:
            s.records.append(rec)
        usage = {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}
        if not stream:
            out = {"id": "chatcmpl-fake", "object": "chat.completion", "created": int(time.time()),
                   "model": body.get("model", "fake"),
                   "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                "finish_reason": "stop"}]}
            if cfg["usage_mode"] == "report":
                out["usage"] = usage
            return JSONResponse(out)
        include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
        step = max(1, int(cfg["stream_chunk_chars"]))
        delay = cfg["stream_chunk_delay_ms"] / 1000

        async def gen():
            def sse(obj):
                return ("data: " + json.dumps(obj) + "\n\n").encode()
            base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                    "created": int(time.time()), "model": body.get("model", "fake")}
            yield sse({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                                            "finish_reason": None}]})
            for i in range(0, len(text), step):
                if delay and i:
                    await asyncio.sleep(delay)
                yield sse({**base, "choices": [{"index": 0, "delta": {"content": text[i:i + step]},
                                                "finish_reason": None}]})
            yield sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            if include_usage and cfg["usage_mode"] == "report":
                yield sse({**base, "choices": [], "usage": usage})
            yield b"data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    finally:
        s.inflight -= 1


async def ctl(request: Request):
    s = st(request.path_params["name"])
    patch = await request.json()
    for k, v in patch.items():
        if k not in DEFAULTS:
            return JSONResponse({"error": f"unknown key {k}"}, status_code=400)
        s.cfg[k] = v
    if "seed" in patch:
        s.rng = random.Random(s.cfg["seed"])
    return JSONResponse(s.cfg)


async def reset(request: Request):
    s = st(request.path_params["name"])
    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        pass
    s.reset_counters()
    if body.get("config"):
        s.cfg = dict(DEFAULTS)
    s.rng = random.Random(s.cfg["seed"])
    return JSONResponse({"ok": True})


async def stats(request: Request):
    s = st(request.path_params["name"])
    out = {"requests": s.requests, "failed": s.failed, "hung": s.hung, "inflight": s.inflight,
           "max_inflight": s.max_inflight, "stream_requests": s.stream_requests, "config": s.cfg}
    if request.query_params.get("records"):
        out["records"] = s.records
    return JSONResponse(out)


async def models(request: Request):
    return JSONResponse({"object": "list", "data": [{"id": "fake", "object": "model"}]})


async def health(request: Request):
    return JSONResponse({"ok": True})


app = Starlette(routes=[
    Route("/{name}/v1/chat/completions", chat, methods=["POST"]),
    Route("/{name}/v1/models", models),
    Route("/_ctl/{name}", ctl, methods=["POST"]),
    Route("/_reset/{name}", reset, methods=["POST"]),
    Route("/_stats/{name}", stats),
    Route("/_health", health),
])

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning", access_log=False)
