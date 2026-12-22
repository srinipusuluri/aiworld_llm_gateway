#!/usr/bin/env python
"""Run the LLM Gateway benchmark suite and render figures/tables.

  python bench/run_all.py --quick                  # tiny N, < 10 min, results/*_quick.json
  python bench/run_all.py --full                   # paper configuration
  python bench/run_all.py --only E1,E3 --quick
  python bench/run_all.py --figures-only --quick   # re-render from existing results JSON
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from common import envinfo  # noqa: E402
from common.config import FULL, QUICK  # noqa: E402

RESULTS = HERE / "results"
FIGURES = HERE / "figures"
TABLES = RESULTS / "tables"
EXPERIMENTS = {
    "E1": "experiments.e01_overhead", "E2": "experiments.e02_throughput", "E3": "experiments.e03_pii",
    "E4": "experiments.e04_injection", "E5": "experiments.e05_resilience", "E6": "experiments.e06_cache",
    "E7": "experiments.e07_limits", "E8": "experiments.e08_cost", "E9": "experiments.e09_routing",
    "E10": "experiments.e10_isolation", "E11": "experiments.e11_streaming", "E12": "experiments.e12_engineering",
}
EXTRA_FIGS = "figgen.diagrams"  # architecture / pipeline / standards heatmap


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--quick", action="store_true")
    g.add_argument("--full", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated experiment ids, e.g. E1,E5")
    ap.add_argument("--out-suffix", default=None, help="suffix for results/figures/tables (default _quick for --quick)")
    ap.add_argument("--figures-only", action="store_true")
    ap.add_argument("--skip-figures", action="store_true")
    a = ap.parse_args()
    mode = "full" if a.full else "quick"
    cfgs = FULL if a.full else QUICK
    suffix = a.out_suffix if a.out_suffix is not None else ("" if a.full else "_quick")
    wanted = [x.strip().upper() for x in a.only.split(",") if x.strip()] or list(EXPERIMENTS)
    RESULTS.mkdir(exist_ok=True)
    TABLES.mkdir(parents=True, exist_ok=True)
    FIGURES.mkdir(exist_ok=True)
    env = envinfo.collect(mode)
    if "warning" in env:
        print("WARNING:", env["warning"])
    summary = {}
    captions: dict[str, list[str]] = {}
    t_all = time.time()
    for eid in wanted:
        mod = importlib.import_module(EXPERIMENTS[eid])
        path = RESULTS / f"{eid}_{mod.NAME_SLUG}{suffix}.json" if hasattr(mod, "NAME_SLUG") else \
            RESULTS / f"{eid}{suffix}.json"
        t0 = time.time()
        res = None
        if a.figures_only:
            if not path.exists():
                print(f"[{eid}] no results at {path.name}, skipped")
                continue
            res = json.loads(path.read_text())
        else:
            print(f"[{eid}] {mod.TITLE} ...", flush=True)
            try:
                res = mod.run(cfgs[eid])
                res = {"experiment": eid, "title": mod.TITLE, "mode": mode, "preliminary": not a.full,
                       "environment": {**env, "experiment_started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                       "elapsed_s": round(time.time() - t0, 1), **res}
                if not a.full:
                    res["watermark"] = "PRELIMINARY: quick smoke run with tiny N; not for publication"
                path.write_text(json.dumps(res, indent=1, default=float))
                print(f"[{eid}] done in {time.time() - t0:.0f}s -> {path.name}", flush=True)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                summary[eid] = f"FAILED: see traceback ({time.time() - t0:.0f}s)"
                continue
        summary[eid] = {"elapsed_s": res.get("elapsed_s")}
        if not a.skip_figures:
            try:
                figs = mod.make_figures(res, FIGURES, suffix) if hasattr(mod, "make_figures") else []
                tabs = mod.make_tables(res, TABLES, suffix) if hasattr(mod, "make_tables") else []
                summary[eid]["figures"] = figs
                summary[eid]["tables"] = tabs
                summary[eid]["md"] = mod.summary_md(res) if hasattr(mod, "summary_md") else ""
                captions[eid] = getattr(mod, "CAPTIONS", {})
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                summary[eid]["figures_error"] = True
    if not a.skip_figures:
        try:
            dm = importlib.import_module(EXTRA_FIGS)
            summary["diagrams"] = {"figures": dm.make_all(FIGURES, TABLES, suffix)}
            captions["diagrams"] = dm.CAPTIONS
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            summary["diagrams"] = "FAILED"
        write_captions(captions, suffix)
        write_summary(summary, env, mode, suffix, time.time() - t_all)
    print(f"total {time.time() - t_all:.0f}s")
    return 0


def write_captions(captions: dict, suffix: str) -> None:
    lines = ["# Figure captions", "", "Generated by bench/run_all.py. File names carry the run suffix when one is used.", ""]
    for eid, caps in captions.items():
        for fname, text in caps.items():
            lines.append(f"- **{fname}{suffix}** ({eid}): {text}")
    (FIGURES / f"captions{suffix}.md").write_text("\n".join(lines) + "\n")


def write_summary(summary: dict, env: dict, mode: str, suffix: str, total_s: float) -> None:
    L = [f"# Benchmark summary ({mode}){' - PRELIMINARY (quick smoke run)' if mode == 'quick' else ''}", "",
         f"- timestamp: {env['timestamp_utc']}", f"- CPU: {env['cpu_model']} ({env['cpu_cores_logical']} logical cores), RAM {env['ram_gb']} GB",
         f"- OS: {env['os']}; Python bench {env['python_bench']}, gateway {env['gateway_packages'].get('python')}",
         f"- gateway code sha256: `{env['gateway_code_sha256']}`", f"- load average at start: {env['loadavg_at_start']}"]
    if "warning" in env:
        L.append(f"- **WARNING**: {env['warning']}")
    L.append(f"- total wall time: {total_s:.0f}s")
    L.append("")
    for eid, s in summary.items():
        L.append(f"## {eid}")
        if isinstance(s, str):
            L += [s, ""]
            continue
        L.append(f"elapsed: {s.get('elapsed_s')} s; figures: {', '.join(s.get('figures', [])) if isinstance(s.get('figures'), list) else s.get('figures')}")
        L.append("")
        if s.get("md"):
            L += [s["md"], ""]
    (RESULTS / f"summary{suffix}.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
