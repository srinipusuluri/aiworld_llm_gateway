"""E2 throughput scaling: req/s and latency vs client concurrency (single worker, sqlite)."""
from __future__ import annotations

import random
import time

import numpy as np
import psutil

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, run_load
from common.procs import Gateway, Upstream
from experiments.e01_overhead import CONFIGS, body_fn_for, provision
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E2"
TITLE = "Throughput scaling vs client concurrency"
CAPTIONS = {
    "fig_e2_throughput": "Sustained request rate versus client concurrency for the gateway (single uvicorn worker, SQLite request log, 50 ms fake upstream) and for direct calls to the upstream. Markers: mean over repetitions; bars: 95% t-interval.",
    "fig_e2_latency": "Client-observed latency (p50 solid, p95 dashed) versus concurrency for the minimal (A) and full (E) configurations.",
}


def run(cfg: dict) -> dict:
    rnd = random.Random(2)
    out: dict = {}
    with Upstream() as up:
        up.configure("primary", latency_ms=cfg["upstream_ms"])
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e2n") as gn, \
                Gateway(up, env={"LIMITS_ENABLED": "true"}, tag="e2l") as gl:
            adn, adl = Admin(gn.url, gn.admin_user, gn.admin_pass), Admin(gl.url, gl.admin_user, gl.admin_pass)
            prov = provision(adn, adl)
            gws = {"nolim": gn, "lim": gl}
            targets = list(cfg["configs"]) + ["direct"]
            idx = {t: 0 for t in targets}
            for conc in cfg["concurrency"]:
                for t in targets:  # warm-up
                    aio(_batch(t, prov, gws, up, cfg["warmup"], conc, 10**6 + idx[t]))
                    idx[t] += cfg["warmup"]
                per = {t: {"tp": [], "lat": [], "cpu": [], "err": 0} for t in targets}
                for rep in range(cfg["reps"]):
                    order = list(targets)
                    rnd.shuffle(order)
                    for t in order:
                        proc = None
                        if t != "direct":
                            proc = psutil.Process(gws[prov[t][0]].proc.pid)
                            c0 = sum(proc.cpu_times()[:2])
                        t0 = time.perf_counter()
                        res = aio(_batch(t, prov, gws, up, cfg["n_per_rep"], conc, idx[t]))
                        wall = time.perf_counter() - t0
                        idx[t] += cfg["n_per_rep"]
                        ok = [r.lat_ms for r in res if r.status == 200]
                        per[t]["err"] += len(res) - len(ok)
                        per[t]["tp"].append(len(ok) / wall)
                        per[t]["lat"].extend(ok)
                        if proc is not None:
                            per[t]["cpu"].append((sum(proc.cpu_times()[:2]) - c0) / wall)
                for t in targets:
                    m, lo, hi = stats.t_ci(per[t]["tp"])
                    out[f"{t}|{conc}"] = {"config": t, "concurrency": conc, "n": len(per[t]["lat"]),
                                          "errors": per[t]["err"], "throughput_rps": {"mean": m, "ci95": [lo, hi],
                                                                                    "reps": per[t]["tp"]},
                                          "latency_ms": stats.summarize(per[t]["lat"]),
                                          "gateway_cpu_util": float(np.mean(per[t]["cpu"])) if per[t]["cpu"] else None}
            adn.close()
            adl.close()
    return {"params": cfg, "configs": CONFIGS, "cells": out,
            "notes": ["single uvicorn worker, sqlite request log, in-memory KV (as shipped)",
                      "gateway_cpu_util = CPU seconds of the gateway process per wall second (1.0 = one saturated core)"]}


async def _batch(t, prov, gws, up, n, conc, start):
    if t == "direct":
        return await run_load(up.base("primary") + "/chat/completions",
                              {"Authorization": "Bearer x", "Content-Type": "application/json"},
                              lambda i: chat_body("fake", i), n, conc, start_index=start)
    which, app = prov[t]
    return await run_load(gws[which].url + "/v1/chat/completions", key_headers(app["key"]), body_fn_for(t),
                          n, conc, start_index=start)


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    cells = res["cells"]
    concs = res["params"]["concurrency"]
    targets = list(res["params"]["configs"]) + ["direct"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, t in enumerate(targets):
        m = [cells[f"{t}|{c}"]["throughput_rps"]["mean"] for c in concs]
        lo = [cells[f"{t}|{c}"]["throughput_rps"]["ci95"][0] for c in concs]
        hi = [cells[f"{t}|{c}"]["throughput_rps"]["ci95"][1] for c in concs]
        ax.errorbar(concs, m, yerr=[np.array(m) - lo, np.array(hi) - m], marker=MARK[j], ls=LS[j], color=PAL[j],
                    capsize=2, label=("gateway " + t) if t != "direct" else "direct upstream")
    ax.set_xscale("log", base=2)
    ax.set_xlabel("client concurrency")
    ax.set_ylabel("throughput (requests/s)")
    ax.legend()
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e2_throughput", suffix)
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, t in enumerate(targets):
        for q, ls in (("p50", "-"), ("p95", "--")):
            ax.plot(concs, [cells[f"{t}|{c}"]["latency_ms"][q] for c in concs], marker=MARK[j], ls=ls, color=PAL[j],
                    label=f"{t if t != 'direct' else 'direct'} {q}")
    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_xlabel("client concurrency")
    ax.set_ylabel("latency (ms)")
    ax.legend(ncol=2, fontsize=6)
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e2_latency", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = []
    for k, c in sorted(res["cells"].items(), key=lambda kv: (kv[1]["config"], kv[1]["concurrency"])):
        tp = c["throughput_rps"]
        rows.append([c["config"], c["concurrency"], tex.ci(tp["mean"], *tp["ci95"], nd=1),
                     c["latency_ms"]["p50"], c["latency_ms"]["p95"], c["latency_ms"]["p99"], c["gateway_cpu_util"]])
    tex.write_table(tabdir / f"tab_e2_throughput{suffix}.tex",
                    ["Target", "Conc.", "Throughput (req/s)", "p50 (ms)", "p95 (ms)", "p99 (ms)", "GW CPU"], rows,
                    "Throughput and latency versus client concurrency (50 ms upstream, one worker).",
                    "tab:e2-throughput", colfmt="lrrrrrr", size=r"\scriptsize")
    return [f"tab_e2_throughput{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = ["| target | conc | req/s | p50 ms | p95 ms | gw CPU |", "|---|---|---|---|---|---|"]
    for k, c in sorted(res["cells"].items(), key=lambda kv: (kv[1]["config"], kv[1]["concurrency"])):
        L.append(f"| {c['config']} | {c['concurrency']} | {c['throughput_rps']['mean']:.1f} | "
                 f"{c['latency_ms']['p50']:.1f} | {c['latency_ms']['p95']:.1f} | {c['gateway_cpu_util'] if c['gateway_cpu_util'] is None else round(c['gateway_cpu_util'],2)} |")
    return "\n".join(L)
