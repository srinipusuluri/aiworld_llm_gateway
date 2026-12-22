"""Aggregator for optional feature routers.

Each module listed in FEATURE_MODULES, if present, must expose `router: APIRouter`. Missing
modules are skipped, so feature work can land independently. Modules are included by main.py.
"""
from __future__ import annotations

import importlib

from fastapi import APIRouter

FEATURE_MODULES = ("anthropic_compat", "embeddings", "batch", "rag", "tools", "limits", "evals",
                   "governance", "secrets", "byok", "config_mgmt", "analytics", "metrics",
                   "alerts", "ha")

router = APIRouter()

for _name in FEATURE_MODULES:
    try:
        _mod = importlib.import_module(f"gateway.routers.{_name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"gateway.routers.{_name}":
            raise
        continue
    router.include_router(_mod.router)
