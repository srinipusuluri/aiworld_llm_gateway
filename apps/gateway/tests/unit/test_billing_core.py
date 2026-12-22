import pytest

from gateway.billing.budgets import BudgetService
from gateway.billing.pricing import compute_cost
from gateway.contracts.chat import Usage
from gateway.contracts.errors import GatewayError
from gateway.contracts.policy import EffectivePolicy
from gateway.contracts.registry import ModelConfig
from gateway.storage.kv import MemoryKV


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def test_compute_cost():
    m = ModelConfig(
        alias="a", provider="p", model_id="m", context_window=1000,
        input_cost_per_1k=0.0025, output_cost_per_1k=0.01,
    )
    assert compute_cost(m, Usage(prompt_tokens=1000, completion_tokens=500)) == 0.0075
    assert compute_cost(m, Usage(prompt_tokens=1, completion_tokens=1)) == 0.000013
    assert compute_cost(m, Usage()) == 0.0


async def test_budget_tokens_and_rollover():
    c = Clock(1_700_000_000.0)  # 2023-11-14 22:13 UTC
    b = BudgetService(MemoryKV(c), c)
    pol = EffectivePolicy(daily_token_budget=1000)
    await b.check("t1", pol, 500)
    await b.record("t1", "app1", 800, 0.5)
    with pytest.raises(GatewayError) as e:
        await b.check("t1", pol, 300)
    assert e.value.code == "quota_exceeded" and e.value.status == 429
    await b.check("t2", pol, 300)  # other tenant unaffected
    u = await b.get_usage("t1")
    assert u == {"date": "2023-11-14", "tokens": 800, "cost_usd": 0.5}
    assert (await b.get_usage("t1", "app1"))["tokens"] == 800
    c.t += 2 * 3600  # past UTC midnight
    await b.check("t1", pol, 300)
    assert (await b.get_usage("t1"))["tokens"] == 0
    assert (await b.get_usage("t1", day="2023-11-14"))["tokens"] == 800


async def test_budget_cost():
    c = Clock(1_700_000_000.0)
    b = BudgetService(MemoryKV(c), c)
    pol = EffectivePolicy(daily_cost_budget_usd=1.0)
    await b.record("t1", None, 10, 0.999999)
    await b.check("t1", pol, 1)
    await b.record("t1", None, 10, 0.000001)
    with pytest.raises(GatewayError) as e:
        await b.check("t1", pol, 1)
    assert e.value.code == "quota_exceeded"
    assert await b.get_usage("t1") == {"date": "2023-11-14", "tokens": 20, "cost_usd": 1.0}


async def test_no_budget_no_limit():
    b = BudgetService(MemoryKV())
    await b.record("t", None, 10**9, 1000.0)
    await b.check("t", EffectivePolicy(), 10**9)
