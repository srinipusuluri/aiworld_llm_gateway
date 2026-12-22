"""UC53: invoke the router, validate the output, re-ask the model on failure.

The repair loop re-uses the normal routing path (breaker, fallback, retry, deadline). Usage of
every call is summed into the returned response so budgets and cost reflect all model calls.
Outcomes (also in `ctx.validation`, the `validation` span and a `validation:<outcome>` flag):
  valid         first reply satisfied the schema
  repaired      valid after N re-asks
  failed_passed still invalid after the re-asks, `on_fail=pass`: the reply is returned as-is
  skipped       nothing to validate (tool call reply)
On `on_fail=error` an exhausted repair budget raises ValidationFailed (HTTP 502,
code `response_validation_failed`).
"""
from __future__ import annotations

from typing import Any

from ..contracts.errors import GatewayError
from ..contracts.provider import ProviderResponse, ProviderUsage
from ..contracts.registry import ModelConfig
from ..core.context import RequestContext
from .response import ValidationSpec, build_repair_messages, check_schema_output, summarize

MIN_REPAIR_BUDGET_S = 1.0  # do not start another model call with less deadline than this


class ValidationFailed(GatewayError):
    def __init__(self, errors: list[str], repairs: int, resp: ProviderResponse,
                 model: ModelConfig) -> None:
        super().__init__(
            "response_validation_failed",
            f"Model output failed schema validation after {repairs} repair attempt(s): "
            f"{summarize(errors)}")
        self.errors, self.repairs, self.resp, self.model = errors, repairs, resp, model


def _sum(a: ProviderUsage, b: ProviderUsage) -> ProviderUsage:
    return ProviderUsage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        total_tokens=(a.total_tokens or a.input_tokens + a.output_tokens)
        + (b.total_tokens or b.input_tokens + b.output_tokens))


def _record(ctx: RequestContext, spec: ValidationSpec, outcome: str, repairs: int,
            errors: list[str]) -> None:
    ctx.validation = {"outcome": outcome, "repairs": repairs, "source": spec.source,
                      "errors": errors[:5]}
    ctx.flags.append(f"validation:{outcome}")
    with ctx.span("validation", outcome=outcome, repairs=repairs, source=spec.source,
                  errors=len(errors)):
        pass


async def invoke_validated(ctx: RequestContext, router: Any, candidates: list[ModelConfig],
                           builder: Any, spec: ValidationSpec
                           ) -> tuple[ProviderResponse, ModelConfig]:
    resp, model = await router.invoke(ctx, candidates, builder)
    if resp.tool_calls and not resp.content:
        _record(ctx, spec, "skipped", 0, [])
        return resp, model
    total = resp.usage
    cap0 = ctx.max_provider_attempts
    repairs = 0
    errors: list[str] = []
    history: list = []  # accumulated (bad reply, repair request) turns
    try:
        while True:
            errors, normalized = check_schema_output(resp.content, spec.schema)
            if not errors:
                resp = resp.model_copy(update={"content": normalized, "usage": total})
                _record(ctx, spec, "repaired" if repairs else "valid", repairs, [])
                return resp, model
            rem = ctx.remaining_s()
            if repairs >= spec.max_repairs or (rem is not None and rem < MIN_REPAIR_BUDGET_S):
                break
            repairs += 1
            history = [*history, *build_repair_messages(resp.content or "", errors,
                                                         spec.schema)]

            def repair_builder(m: ModelConfig, _extra=history, _base=builder):
                p = _base(m)
                p.messages = [*p.messages, *_extra]
                return p

            if cap0:  # the provider-attempt budget applies per model call, not per request
                ctx.max_provider_attempts = len(ctx.attempts) + cap0
            resp, model = await router.invoke(ctx, candidates, repair_builder)
            total = _sum(total, resp.usage)
    finally:
        ctx.max_provider_attempts = cap0
    resp = resp.model_copy(update={"usage": total})
    if spec.on_fail == "pass":
        _record(ctx, spec, "failed_passed", repairs, errors)
        return resp, model
    _record(ctx, spec, "failed", repairs, errors)
    raise ValidationFailed(errors, repairs, resp, model)
