"""Pure helpers for non-static routing strategies (weighted / canary / latency / round_robin).

Everything here is deterministic given its inputs: selection hashes stable identifiers
(request id for weighted, tenant+user for canary) so tests and sticky assignment are
reproducible.
"""
from __future__ import annotations

import hashlib

LATENCY_ALPHA = 0.3
LATENCY_TTL_S = 7 * 24 * 3600


def unit_hash(*parts: str) -> float:
    """Deterministic float in [0, 1) derived from the parts."""
    digest = hashlib.sha256(":".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def pick_weighted(targets: list[str], weights: dict[str, float], key: str, alias: str) -> int:
    """Index of the target chosen by weight; targets with weight <= 0 are never primary."""
    cands = [(i, float(weights.get(t, 0.0))) for i, t in enumerate(targets)]
    cands = [(i, w) for i, w in cands if w > 0]
    if not cands:
        return 0
    total = sum(w for _, w in cands)
    x = unit_hash("weighted", alias, key) * total
    acc = 0.0
    for i, w in cands:
        acc += w
        if x < acc:
            return i
    return cands[-1][0]


def is_canary(percent: float, alias: str, tenant: str, user: str) -> bool:
    return unit_hash("canary", alias, tenant, user) * 100.0 < percent


def ewma(old: float | None, sample_ms: float, alpha: float = LATENCY_ALPHA) -> float:
    return sample_ms if old is None else old * (1 - alpha) + sample_ms * alpha


def latency_key(provider: str, model_id: str) -> str:
    return f"lat:ewma:{provider}:{model_id}"
