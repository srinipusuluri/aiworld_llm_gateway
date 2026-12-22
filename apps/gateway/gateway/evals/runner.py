"""Offline eval runner. Every unit (item x target) is a REAL pipeline call made with the
caller's identity, so rate limits, budgets, guardrails, fallback and logging all apply.

Serverless-safe: a slice stops starting new units at ~85% of REQUEST_DEADLINE_S, and units are
claimed atomically (unique (run, item, target) row) so overlapping /continue calls never
double-process. The caller drives a run to completion by repeating POST .../continue.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from ..contracts.chat import ChatCompletionRequest, ChatMessage, GatewayOptions
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.context import RequestContext
from ..core.ids import request_id as new_request_id
from ..guardrails.pii import redact_text
from ..prompts.templates import render_template
from ..providers.embeddings import embed_texts
from . import metrics
from .models import MAX_OUTPUT_CHARS, DatasetItem, Result, Run, Target
from .scorers import ScoreInput, run_scorers

log = logging.getLogger("gateway.evals")
DEADLINE_FRACTION = 0.85
JUDGE_MAX_TOKENS = 300
# Gateway rate/concurrency limits: the unit is released and the slice stops (resumable).
THROTTLE_CODES = frozenset({"rate_limit_exceeded", "call_quota_exceeded",
                            "token_rate_exceeded", "concurrency_limit_exceeded"})


def assign_item_ids(items: list[DatasetItem]) -> list[DatasetItem]:
    seen: set[str] = set()
    out = []
    for n, it in enumerate(items, 1):
        iid = it.id or f"item-{n}"
        base, k = iid, 2
        while iid in seen:
            iid = f"{base}-{k}"
            k += 1
        seen.add(iid)
        out.append(it.model_copy(update={"id": iid}))
    return out


def prompt_text_of(item: DatasetItem) -> str:
    inp = item.input
    if isinstance(inp, str):
        return inp
    if isinstance(inp.get("prompt"), str):
        return inp["prompt"]
    for m in reversed(inp.get("messages") or []):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            return c if isinstance(c, str) else json.dumps(c)
    return ""


def _sub_vars(text: str, variables: dict[str, str]) -> str:
    try:
        return render_template(text, variables) if "{{" in text else text
    except GatewayError:  # unresolved variables are left in place
        return text


def build_request(target: Target, item: DatasetItem, run_id: str) -> ChatCompletionRequest:
    inp = item.input
    variables: dict[str, str] = {}
    if isinstance(inp, dict):
        variables = {str(k): str(v) for k, v in (inp.get("variables") or {}).items()}
    if isinstance(inp, str):
        messages = [ChatMessage(role="user", content=inp)]
    elif isinstance(inp.get("messages"), list):
        messages = [ChatMessage.model_validate(m) for m in inp["messages"]]
    else:
        messages = [ChatMessage(role="user", content=inp["prompt"])]
    if variables:
        messages = [m.model_copy(update={"content": _sub_vars(m.content, variables)})
                    if isinstance(m.content, str) else m for m in messages]
    gw: dict[str, Any] = {"cache": False, **target.gateway,
                          "tags": {"eval_run": run_id, "eval_item": str(item.id)}}
    if target.prompt_template:
        gw["prompt_template"] = target.prompt_template
        gw["variables"] = variables
    return ChatCompletionRequest(model=target.model, messages=messages, stream=False,
                                 gateway=GatewayOptions(**gw), **target.params)


def _output_text(resp) -> str:
    msg = resp.choices[0].message
    if msg.content:
        return msg.content if isinstance(msg.content, str) else json.dumps(
            [p.model_dump(exclude_none=True) for p in msg.content])
    if msg.tool_calls:
        return json.dumps([{"name": c.function.get("name"),
                            "arguments": c.function.get("arguments")} for c in msg.tool_calls])
    return ""


def redact_cap(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    return redact_text(text[: limit * 2]).text[:limit]


class Runner:
    def __init__(self, app_state: Any, identity: Identity) -> None:
        self.st = app_state
        self.identity = identity
        self.tenant_id = identity.effective_tenant_id
        self.repo = app_state.store.evals

    # ---- gateway calls
    async def _call(self, req: ChatCompletionRequest, deadline: float):
        rid = new_request_id()
        ctx = RequestContext(request_id=rid, identity=self.identity, request=req,
                             deadline=deadline)
        try:
            return (await self.st.pipeline.run(ctx)).response, rid, None
        except GatewayError as e:
            return None, rid, e.code
        except Exception:  # noqa: BLE001
            log.exception("eval unit failed request_id=%s", rid)
            return None, rid, "internal_error"

    def judge_fn(self, run_id: str, deadline: float):
        async def judge(model: str, prompt: str) -> str:
            req = ChatCompletionRequest(
                model=model, messages=[ChatMessage(role="user", content=prompt)],
                temperature=0, max_tokens=JUDGE_MAX_TOKENS,
                gateway=GatewayOptions(cache=False, tags={"eval_run": run_id,
                                                          "eval_role": "judge"}))
            resp, _, code = await self._call(req, deadline)
            if resp is None:
                raise GatewayError("provider_error", f"judge call failed: {code}")
            return _output_text(resp)
        return judge

    def embed_fn(self):
        async def embed(model: str, texts: list[str]) -> list[list[float]]:
            return await embed_texts(self.st, self.tenant_id, model, texts)
        return embed

    # ---- one unit
    async def execute_unit(self, run: Run, item: DatasetItem, idx: int, deadline: float
                           ) -> Result | None:
        """Run + score one unit; None when the gateway throttled it (claim released)."""
        target = run.targets[idx]
        label = target.display()
        res = Result(id=f"{run.id}:{idx}:{item.id}", tenant_id=run.tenant_id, run_id=run.id,
                     item_id=str(item.id), target_idx=idx, target_label=label)
        try:
            req = build_request(target, item, run.id)
        except Exception as exc:  # noqa: BLE001 - malformed item input
            res.status, res.error_code = "error", "invalid_request"
            res.output = f"invalid item input: {type(exc).__name__}"
            await self._finish(run, res, item, ScoreInput(item=item, error_code="invalid_request"))
            return res
        resp, rid, code = await self._call(req, deadline)
        res.request_id = rid
        if code in THROTTLE_CODES:
            await self.repo.release_claim(run.tenant_id, run.id, str(item.id), idx)
            return None
        inp = ScoreInput(item=item, prompt_text=prompt_text_of(item),
                         judge=self.judge_fn(run.id, deadline), embed=self.embed_fn())
        if resp is None:
            res.status, res.error_code = "error", code
            inp.error_code = code
        else:
            gw = resp.gateway
            res.status = "ok"
            raw = _output_text(resp)
            res.latency_ms, res.cost_usd = gw.latency_ms, gw.cost_usd
            res.input_tokens, res.output_tokens = (resp.usage.prompt_tokens,
                                                   resp.usage.completion_tokens)
            res.provider, res.fallback_used = gw.provider, gw.fallback_used
            res.flags = list(gw.guardrail_flags)
            inp.output, inp.latency_ms, inp.cost_usd, inp.flags = (
                raw, gw.latency_ms, gw.cost_usd, res.flags)
        await self._finish(run, res, item, inp)
        return res

    async def _finish(self, run: Run, res: Result, item: DatasetItem, inp: ScoreInput) -> None:
        res.scores = await run_scorers(run.scorers, inp)
        res.score = round(sum(s.score for s in res.scores) / len(res.scores), 4)
        res.passed = all(s.passed for s in res.scores)
        res.output = redact_cap(inp.output) if inp.output else res.output
        await self.repo.finish_result(run.tenant_id, res)

    # ---- slice
    async def process(self, run: Run, limit: int) -> dict[str, Any]:
        t0 = time.monotonic()
        budget = max(0.05, float(self.st.settings.request_deadline_s) * DEADLINE_FRACTION)
        end = t0 + budget
        items = {str(i.id): i for i in await self.repo.run_items(run.tenant_id, run.id)}
        state = await self.repo.unit_state(run.tenant_id, run.id)
        pending = [(iid, idx) for iid in items for idx in range(len(run.targets))
                   if state.get((iid, idx)) in (None, "claimed")]
        counter: dict[str, Any] = {"claimed": 0, "next": 0, "throttled": False}
        if run.started_at is None:
            await self.repo.update_run(run.tenant_id, run.id, status="running",
                                       started_at=datetime.now(UTC))

        async def worker() -> None:
            while (counter["claimed"] < limit and time.monotonic() < end
                   and not counter["throttled"]):
                n = counter["next"]
                if n >= len(pending):
                    return
                counter["next"] = n + 1
                iid, idx = pending[n]
                counter["claimed"] += 1  # reserve a slot before awaiting (no overshoot)
                if not await self.repo.claim(run.tenant_id, run.id, iid, idx,
                                             run.targets[idx].display()):
                    counter["claimed"] -= 1
                    continue
                if await self.execute_unit(run, items[iid], idx, end) is None:
                    counter["throttled"] = True
                    counter["claimed"] -= 1

        conc = max(1, min(run.concurrency, 8))
        if type(self.st.store.engine.pool).__name__ == "StaticPool":
            conc = 1  # in-memory SQLite shares ONE connection; interleaved transactions break
        await asyncio.gather(*[worker() for _ in range(conc)])
        out = await self._refresh(run, counter["claimed"], time.monotonic() - t0)
        if counter["throttled"]:
            out["throttled"] = True  # gateway limits hit; call continue again later
        return out

    async def _refresh(self, run: Run, processed: int, secs: float) -> dict[str, Any]:
        state = await self.repo.unit_state(run.tenant_id, run.id)
        done = sum(1 for s in state.values() if s != "claimed")
        vals: dict[str, Any] = {"done_units": done}
        if done >= run.total_units:
            results = await self.repo.all_results(run.tenant_id, run.id)
            vals.update(status="completed", finished_at=datetime.now(UTC),
                        aggregates=metrics.aggregate_run(run, results))
        else:
            vals["status"] = "running"
        await self.repo.update_run(run.tenant_id, run.id, **vals)
        return {"processed": processed, "done_units": done, "total_units": run.total_units,
                "status": vals["status"], "elapsed_s": round(secs, 3),
                "remaining_units": max(0, run.total_units - done)}
