#!/usr/bin/env python
"""Run the LLM Gateway use-case suite.

  apps/gateway/.venv/bin/python demo/run_usecases.py [--only UC03 ...] [--base-url URL] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from usecases import (  # noqa: E402,F401
    scenarios_agents, scenarios_core, scenarios_evals, scenarios_features, scenarios_ha, scenarios_limits, scenarios_new, scenarios_resilience, scenarios_security, scenarios_analytics, scenarios_governance, scenarios_config, scenarios_validation, scenarios_secrets)
from usecases.common import (  # noqa: E402
    register_placeholders, DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_USER, DEFAULT_API_KEY, DEFAULT_BASE_URL, REGISTRY,
    env_default, env_from_args, run_scenario)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", nargs="*", help="scenario ids, e.g. UC03 UC07")
    p.add_argument("--type", help="only scenarios whose Type contains this text (case-insensitive)")
    p.add_argument("--subtype", help="only scenarios whose Subtype contains this text")
    p.add_argument("--base-url", default=env_default("GATEWAY_URL", DEFAULT_BASE_URL))
    p.add_argument("--admin-user", default=env_default("ADMIN_USERNAME", DEFAULT_ADMIN_USER))
    p.add_argument("--admin-password", default=env_default("ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD))
    p.add_argument("--api-key", default=env_default("DEMO_API_KEY", DEFAULT_API_KEY))
    p.add_argument("--json", help="write results to this file")
    p.add_argument("--list", action="store_true", help="list scenarios and exit")
    a = p.parse_args()
    register_placeholders()
    if a.list:
        for sid in sorted(REGISTRY):
            print(REGISTRY[sid].label)
        return 0
    ids = sorted(REGISTRY) if not a.only else [i.upper() for i in a.only]
    if a.type:
        ids = [i for i in ids if i in REGISTRY and a.type.lower() in REGISTRY[i].type.lower()]
    if a.subtype:
        ids = [i for i in ids if i in REGISTRY and a.subtype.lower() in REGISTRY[i].subtype.lower()]
    unknown = [i for i in ids if i not in REGISTRY]
    if unknown:
        print("unknown scenario(s):", unknown, "known:", sorted(REGISTRY))
        return 2
    env = env_from_args(a)
    print(f"Gateway: {env.base}   admin: {env.admin_user}   run: {env.run_id}")
    results = [run_scenario(REGISTRY[i], env) for i in ids]
    print(f"\n{'=' * 78}\nSUMMARY\n{'=' * 78}")
    print(f"{'ID':<6}{'RESULT':<9}{'CHECKS':<9}{'SECS':<7}{'TYPE':<27}{'SUBTYPE':<23}NAME")
    for r in results:
        ok = sum(c["ok"] for c in r["checks"])
        res = "SKIPPED" if r["skipped"] else "PASS" if r["passed"] else "FAIL"
        chk = "-" if r["skipped"] else f"{ok}/{len(r['checks'])}"
        print(f"{r['id']:<6}{res:<9}{chk:<9}{r['seconds']:<7}{r['type'][:26]:<27}{r['subtype'][:22]:<23}{r['name']}")
    failed = [r["id"] for r in results if not r["passed"] and not r["skipped"]]
    skipped = [r["id"] for r in results if r["skipped"]]
    ran = len(results) - len(skipped)
    print(f"\n{ran - len(failed)}/{ran} passed, {len(skipped)} skipped (feature not available yet)"
          + (f"   FAILED: {', '.join(failed)}" if failed else ""))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"base_url": env.base, "results": results}, f, indent=2, default=str)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
