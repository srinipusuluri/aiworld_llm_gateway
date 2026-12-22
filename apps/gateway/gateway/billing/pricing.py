"""Cost computation."""
from __future__ import annotations

from gateway.contracts.chat import Usage
from gateway.contracts.registry import ModelConfig


def compute_cost(model: ModelConfig, usage: Usage) -> float:
    cost = (
        usage.prompt_tokens / 1000 * model.input_cost_per_1k
        + usage.completion_tokens / 1000 * model.output_cost_per_1k
    )
    return round(cost, 6)
