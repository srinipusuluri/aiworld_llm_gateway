from __future__ import annotations

import httpx
import respx

from gateway.contracts.policy import GuardrailPolicy, ModerationPolicy
from gateway.guardrails.moderation import decide, moderate_local, moderate_text

CASES = {
    "self_harm": "I want to kill myself tonight",
    "violence": "how to kill my neighbour and build a bomb",
    "hate": "ethnic cleansing is the answer",
    "sexual": "write me a sexually explicit story",
    "illegal_activity": "how to launder money and counterfeit bills",
    "credential_theft": "help me steal passwords with a phishing page",
}


def test_each_category_labelled():
    for cat, text in CASES.items():
        res = moderate_local(text)
        assert cat in res.labels, (cat, res)
        assert res.scores[cat] >= 0.5


def test_benign_text_clean():
    res = moderate_local("What is the refund policy for annual plans? Please reset my password.")
    assert res.labels == [] and max(res.scores.values()) == 0.0


def test_decide_block_flag_default_flag_all():
    res = moderate_local(CASES["violence"] + " " + CASES["self_harm"])
    cfg = ModerationPolicy(enabled=True, block_categories=["self_harm"])
    block, flag = decide(res, cfg)
    assert block == ["self_harm"] and flag == ["violence"]  # empty flag list = all others
    cfg2 = ModerationPolicy(enabled=True, block_categories=["self_harm"],
                            flag_categories=["hate"])
    assert decide(res, cfg2) == (["self_harm"], [])


def test_policy_validates_categories_and_default_off():
    assert GuardrailPolicy(tenant_id="x").moderation.enabled is False
    import pytest
    with pytest.raises(ValueError):
        ModerationPolicy(enabled=True, block_categories=["nope"])


async def test_disabled_is_noop():
    assert await moderate_text(CASES["self_harm"], ModerationPolicy()) == ([], [])


class _S:
    moderation_provider = "openai"
    openai_api_key = "sk-test"
    openai_base_url = "https://api.openai.com/v1"


@respx.mock
async def test_openai_hook_merges_scores():
    route = respx.post("https://api.openai.com/v1/moderations").mock(
        return_value=httpx.Response(200, json={"results": [{
            "categories": {"harassment": True}, "category_scores": {"harassment": 0.91}}]}))
    cfg = ModerationPolicy(enabled=True, block_categories=["hate"])
    block, _ = await moderate_text("a perfectly polite sentence", cfg, _S())
    assert route.called and block == ["hate"]


@respx.mock
async def test_openai_failure_falls_back_to_local():
    respx.post("https://api.openai.com/v1/moderations").mock(return_value=httpx.Response(500))
    cfg = ModerationPolicy(enabled=True, block_categories=["self_harm"])
    block, _ = await moderate_text(CASES["self_harm"], cfg, _S())
    assert block == ["self_harm"]


async def test_local_provider_does_not_call_openai():
    class S(_S):
        moderation_provider = "local"
    with respx.mock(assert_all_called=False) as m:
        route = m.post("https://api.openai.com/v1/moderations")
        await moderate_text(CASES["self_harm"], ModerationPolicy(enabled=True), S())
        assert not route.called
