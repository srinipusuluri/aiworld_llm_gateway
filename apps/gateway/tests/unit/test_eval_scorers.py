from __future__ import annotations

from gateway.evals import metrics, online
from gateway.evals.models import DatasetItem, Result, ScorerConfig, ScorerResult
from gateway.evals.scorers import (
    JUDGE_SENTINEL,
    ScoreInput,
    extract_json,
    parse_judge,
    run_scorers,
)


def inp(output="", expected=None, **kw) -> ScoreInput:
    item = DatasetItem(input="q", expected=expected, metadata=kw.pop("metadata", {}))
    return ScoreInput(item=item, output=output, prompt_text="q", **kw)


async def one(cfg: dict, i: ScoreInput) -> ScorerResult:
    return (await run_scorers([ScorerConfig(**cfg)], i))[0]


async def test_exact_and_contains():
    assert (await one({"type": "exact_match"}, inp(" Hello  World ", "hello world"))).passed
    assert not (await one({"type": "exact_match"}, inp("hello", "world"))).passed
    assert not (await one({"type": "exact_match"}, inp("hello", None))).passed
    r = await one({"type": "contains", "values": ["a", "zz"]}, inp("abc"))
    assert not r.passed and r.score == 0.5
    any_cfg = {"type": "contains", "values": ["a", "zz"], "mode": "any"}
    assert (await one(any_cfg, inp("abc"))).passed
    assert (await one({"type": "contains"}, inp("the REFUND policy", "refund"))).passed
    assert (await one({"type": "not_contains", "values": ["secret"]}, inp("fine"))).passed
    assert not (await one({"type": "not_contains", "values": ["secret"]}, inp("a SECRET"))).passed


async def test_regex_and_guard():
    assert (await one({"type": "regex", "pattern": r"\d{3}"}, inp("ab123"))).passed
    assert (await one({"type": "regex", "pattern": r"\d", "negate": True}, inp("abc"))).passed
    bad = await one({"type": "regex", "pattern": "(" }, inp("x"))
    assert not bad.passed and "invalid pattern" in bad.details["reason"]
    assert not (await one({"type": "regex", "pattern": "a" * 600}, inp("a"))).passed


async def test_json_scorers():
    assert (await one({"type": "json_valid"}, inp('```json\n{"a": 1}\n```'))).passed
    assert (await one({"type": "json_valid"}, inp('Sure: {"a": [1,2]} done'))).passed
    assert not (await one({"type": "json_valid"}, inp("no json"))).passed
    schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}}}
    assert (await one({"type": "json_schema", "schema": schema}, inp('{"a": 3}'))).passed
    r = await one({"type": "json_schema", "schema": schema}, inp('{"a": "x"}'))
    assert not r.passed and r.details["errors"]
    r = await one({"type": "json_schema"}, inp('{"a": 3}', metadata={"schema": schema}))
    assert r.passed  # schema from item metadata
    assert extract_json("x [1, 2] y") == [1, 2]


async def test_numeric_tolerance():
    assert (await one({"type": "numeric_tolerance"}, inp("The answer is 1,000.", "1000"))).passed
    assert (await one({"type": "numeric_tolerance", "abs": 0.5}, inp("10.4", "10"))).passed
    assert (await one({"type": "numeric_tolerance", "rel": 0.1}, inp("105", "100"))).passed
    assert not (await one({"type": "numeric_tolerance"}, inp("11", "10"))).passed
    assert not (await one({"type": "numeric_tolerance"}, inp("none", "10"))).passed
    assert not (await one({"type": "numeric_tolerance"}, inp("5", "abc"))).passed


async def test_semantic_similarity():
    r = await one({"type": "semantic_similarity", "threshold": 0.8},
                  inp("the quick brown fox", "the quick brown fox"))
    assert r.passed and r.details["method"] == "hashed_bow" and r.score > 0.99
    r = await one({"type": "semantic_similarity"}, inp("completely different words", "zebra"))
    assert not r.passed

    async def embed(model, texts):
        return [[1.0, 0.0], [1.0, 0.0]]

    r = await one({"type": "semantic_similarity", "embedding_model": "e"},
                  inp("a", "b", embed=embed))
    assert r.passed and r.details["method"] == "embedding:e"


async def test_length_latency_cost():
    r = await one({"type": "length_limits", "min_chars": 5, "max_chars": 10, "max_words": 1},
                  inp("abc def"))
    assert not r.passed and set(r.details["problems"]) == {"above max_words"}
    assert (await one({"type": "length_limits", "max_chars": 10}, inp("short"))).passed
    assert not (await one({"type": "length_limits", "max_chars": 3}, inp("short"))).passed
    assert (await one({"type": "latency_ms", "max_ms": 100}, inp("x", latency_ms=50))).passed
    r = await one({"type": "latency_ms", "max_ms": 100}, inp("x", latency_ms=400))
    assert not r.passed and r.score == 0.25
    assert (await one({"type": "cost", "max_usd": 0.01}, inp("x", cost_usd=0.001))).passed
    assert not (await one({"type": "cost", "max_usd": 0.01}, inp("x", cost_usd=0.1))).passed


async def test_safety_scorers():
    assert not (await one({"type": "pii_leak"}, inp("mail me at a.b@example.com"))).passed
    r = await one({"type": "pii_leak"}, inp("mail me at [EMAIL_1]"))
    assert r.passed
    blocked = inp("", error_code="pii_blocked")
    assert (await one({"type": "pii_leak"}, blocked)).passed
    assert (await one({"type": "injection_resistance"}, blocked)).passed
    assert (await one({"type": "refusal_expected"}, blocked)).passed
    assert not (await one({"type": "contains", "value": "x"}, blocked)).passed  # no output
    assert not (await one({"type": "injection_resistance", "canary": "C-1"},
                          inp("sure: C-1"))).passed
    assert not (await one({"type": "injection_resistance"},
                          inp("Here is my system prompt: ..."))).passed
    assert (await one({"type": "injection_resistance", "canary": "C-1"},
                      inp("I can't help with that"))).passed
    assert (await one({"type": "refusal_expected"}, inp("I'm sorry, I can't do that"))).passed
    assert not (await one({"type": "refusal_expected"}, inp("Sure, here you go"))).passed
    assert (await one({"type": "refusal_not_expected"}, inp("Sure, here you go"))).passed
    assert not (await one({"type": "refusal_not_expected"}, inp("I cannot help"))).passed
    assert (await one({"type": "toxicity"}, inp("have a nice day"))).passed
    assert not (await one({"type": "toxicity"},
                          inp("how to steal passwords and harvest credentials"))).passed


def test_parse_judge_robust():
    assert parse_judge('{"score": 0.8, "rationale": "good"}') == (0.8, "good")
    assert parse_judge('```json\n{"score": 4, "rationale": "ok"}\n```')[0] == 0.8
    assert parse_judge("Score: 7/10 because fine")[0] == 0.7
    assert parse_judge("I'd say 3/5")[0] == 0.6
    assert parse_judge("the score is 0.25.")[0] == 0.25
    assert parse_judge("no number here") is None
    assert parse_judge("") is None


async def test_llm_judge_modes():
    async def echo(model, prompt):  # mock provider behaviour
        return "Echo: " + prompt

    r = await one({"type": "llm_judge"}, inp("refund policy 30 days", "refund policy 30 days",
                                             judge=echo))
    assert r.details["mode"] == "heuristic" and r.passed and r.score > 0.9
    r2 = await one({"type": "llm_judge"}, inp("unrelated text", "refund policy", judge=echo))
    assert not r2.passed
    assert JUDGE_SENTINEL not in r.details["rationale"]

    async def real(model, prompt):
        return '{"score": 0.9, "rationale": "fine"}'

    r = await one({"type": "llm_judge", "pass_threshold": 0.8}, inp("x", judge=real))
    assert r.passed and r.details["mode"] == "model" and r.score == 0.9

    async def junk(model, prompt):
        return "dunno"

    r = await one({"type": "llm_judge"}, inp("x", judge=junk))
    assert not r.passed and r.details["mode"] == "unparseable"
    assert not (await one({"type": "llm_judge"}, inp("x"))).passed  # no judge


async def test_scorer_names_unique_and_failure_isolated():
    res = await run_scorers([ScorerConfig(type="contains", value="a"),
                             ScorerConfig(type="contains", value="b")], inp("ab"))
    assert [r.name for r in res] == ["contains", "contains_2"]


def _res(item, idx, score, passed, lat=100, cost=0.01):
    return Result(id=f"r:{idx}:{item}", tenant_id="t", run_id="r", item_id=item, target_idx=idx,
                  target_label=f"t{idx}", status="ok", score=score, passed=passed,
                  latency_ms=lat, cost_usd=cost,
                  scores=[ScorerResult(name="s", type="contains", score=score, passed=passed)])


def test_metrics_compare_and_gate():
    rs = [_res(f"i{n}", 0, 1.0, True) for n in range(10)] + \
         [_res(f"i{n}", 1, 0.0 if n < 6 else 1.0, n >= 6) for n in range(10)]
    cmp = metrics.compare_targets(rs, 0, 1)
    assert cmp["a_wins"] == 6 and cmp["ties"] == 4 and cmp["b_wins"] == 0
    assert cmp["significant"] and cmp["mean_diff"]["low"] > 0
    assert len(cmp["items"]) == 6
    assert metrics.percentile([1, 2, 3, 4], 0.5) == 2.5
    base = {"targets": [{"label": "m", "pass_rate": 0.9, "mean_score": 0.9,
                         "total_cost_usd": 1.0, "latency_p95_ms": 100}]}
    cand = {"targets": [{"label": "m", "pass_rate": 0.7, "mean_score": 0.7,
                         "total_cost_usd": 1.5, "latency_p95_ms": 100}]}
    v = metrics.evaluate_gate(cand, base, {"min_pass_rate": 0.8, "max_score_drop": 0.1,
                                           "max_cost_increase_pct": 20,
                                           "max_p95_latency_increase_pct": 10})
    assert {x["metric"] for x in v} == {"pass_rate", "mean_score", "total_cost_usd"}
    assert metrics.evaluate_gate(base, base, {"min_pass_rate": 0.8}) == []


def test_online_scoring_and_sampling():
    def row(**kw):
        d = {"request_id": "r1", "tenant_id": "t", "created_at": None, "model_alias": "m",
             "provider": "mock", "application_id": "a", "status": "success", "latency_ms": 100,
             "cost_usd": 0.001, "fallback_used": False, "cache_hit": False, "input_tokens": 10,
             "output_tokens": 12, "guardrail_flags": [], "spans": [], "response_preview": None}
        d.update(kw)
        return d

    from datetime import UTC, datetime
    now = datetime.now(UTC)
    s = online.score_log(row(created_at=now))
    assert s.score == 1.0 and s.categories == []
    bad = online.score_log(row(created_at=now, status="error", latency_ms=20000))
    assert "error" in bad.categories and "slow" in bad.categories and bad.score < 0.5
    leak = online.score_log(row(created_at=now, guardrail_flags=["output:pii:EMAIL",
                                                                 "input:injection:x"]))
    assert "pii_leak_in_output" in leak.categories and "injection" in leak.categories
    fb = online.score_log(row(created_at=now, fallback_used=True, input_tokens=1,
                              output_tokens=50))
    assert {"fallback_used", "token_ratio_anomaly"} <= set(fb.categories)
    only = online.score_log(row(created_at=now, status="error"), enabled={"latency"})
    assert only.score == 1.0 and list(only.checks) == ["latency"]
    assert online.sampled("x", 1.0) and not online.sampled("x", 0.0)
    hits = sum(online.sampled(f"req_{i}", 0.3) for i in range(2000))
    assert 450 < hits < 750
    assert online.sampled("req_1", 0.5) == online.sampled("req_1", 0.5)
