"""F5 limits & safety controls. See enforcer.py for the pipeline integration contract."""
from __future__ import annotations

from .enforcer import (
    LimitDecision,
    LimitsEnforcer,
    apply_run_header,
    rebuild_pause_index,
    sanitize_run_id,
)
from .errors import LimitError


def get_enforcer(state) -> LimitsEnforcer:
    """Lazily build the shared enforcer on `app.state` (kv/store/settings must be set)."""
    enf = getattr(state, "limits_enforcer", None)
    if enf is None:
        enf = LimitsEnforcer(state.kv, state.store, getattr(state, "settings", None))
        state.limits_enforcer = enf
    return enf


__all__ = ["LimitDecision", "LimitError", "LimitsEnforcer", "apply_run_header",
           "get_enforcer", "rebuild_pause_index", "sanitize_run_id"]
