"""UC54: same-provider retry decisions (exponential backoff + jitter, Retry-After).

Pure functions: the router owns the loop. A failed call is retried against the SAME provider
only when the error is transient (429 / 5xx / timeout / connection error), the policy allows
another attempt, the attempt budget and the request deadline leave room, and no byte has been
streamed to the client yet. Auth errors and non-retryable 4xx are never retried.
"""
from __future__ import annotations

import random

from ..contracts.policy import RetryPolicy
from ..contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderNotConfigured,
)

MIN_DEADLINE_MARGIN_S = 0.25  # leave this much of the deadline for the retried call itself


def is_retryable(err: ProviderError) -> bool:
    if isinstance(err, ProviderAuthError | ProviderBadRequest | ProviderNotConfigured):
        return False
    return bool(err.retryable)


def backoff_s(policy: RetryPolicy, retry_no: int, retry_after_s: float | None = None,
              rng: random.Random | None = None) -> float:
    """Seconds to wait before retry number `retry_no` (1 = first retry).

    Exponential `base_ms * 2^(n-1)` capped at `max_ms`; with jitter the wait is uniformly in
    [half, full] of that value ("equal jitter"). A server Retry-After is a floor.
    """
    exp = min(float(policy.max_ms), float(policy.base_ms) * (2 ** max(0, retry_no - 1)))
    wait_ms = exp
    if policy.jitter:
        wait_ms = exp / 2 + (rng or random).uniform(0, exp / 2)
    wait = wait_ms / 1000.0
    if retry_after_s is not None:
        wait = max(wait, retry_after_s)
    return wait


def plan_retry(policy: RetryPolicy | None, err: ProviderError, retry_no: int, *,
               attempts_used: int, attempt_cap: int | None, remaining_s: float | None,
               rng: random.Random | None = None) -> float | None:
    """Return the seconds to sleep before retrying, or None when the caller must move on.

    `retry_no` is the number of the retry about to be made (1 for the first). `attempts_used`
    counts every provider attempt already logged for the request.
    """
    if policy is None or policy.max_attempts <= 1 or not is_retryable(err):
        return None
    if retry_no >= policy.max_attempts:  # max_attempts is the TOTAL calls per provider
        return None
    if attempt_cap and attempts_used >= attempt_cap:
        return None
    ra = err.retry_after_s
    if ra is not None and ra > policy.retry_after_cap_s:
        return None  # upstream asks for a longer pause than we will hold the request: fall back
    wait = backoff_s(policy, retry_no, ra, rng)
    if remaining_s is not None and wait + MIN_DEADLINE_MARGIN_S >= remaining_s:
        return None
    return wait
