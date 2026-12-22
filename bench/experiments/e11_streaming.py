"""E11 end-to-end streaming: time-to-first-token and inter-chunk gaps, gateway vs direct upstream."""
from __future__ import annotations

import asyncio

import httpx
import numpy as np

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, stream_once
from common.procs import Gateway, Upstream
from experiments.e01_overhead import MOD, TERMS
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E11"
TITLE = "End-to-end streaming latency"
CAPTIONS = {
    "fig_e11_ttft": "Time to first content chunk (median, bootstrap 95% CI) for direct upstream, gateway without output guardrails (A) and gateway with output PII redaction / blocked-term scanning (E), versus response length. The 128-character hold-back delays first output on responses shorter than the window.",
    "fig_e11_gaps": "Distribution of gaps between consecutive content chunks (log scale) for the three targets at 60 output tokens.",
}


async def collect(url, hdr, body_fn, n, conc):
    out = []
    async with httpx.AsyncClient(timeout=120, limits=httpx.Limits(max_connections=conc + 4)) as c:
        sem = asyncio.Semaphore(conc)

        async def one(i):
            async with sem:
                out.append(await stream_once(c, url, hdr, body_fn(i)))
        await asyncio.gather(*[one(i) for i in range(n)])
    return [o for o in out if o["status"] == 200 and o["ttft_ms"] is not None]


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg, "cells": {}}
    lengths = sorted({max(8, cfg["out_tokens"] // 3), cfg["out_tokens"], cfg["out_tokens"] * 3})
    with Upstream() as up:
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e11") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            tA = ad.tenant("e11a", pii_mode="off", injection=False, output_redaction=False)
            tE = ad.tenant("e11e", pii_mode="redact", injection=True, output_redaction=True, moderation=MOD, blocked_terms=TERMS)
            keys = {"A": next(iter(tA["apps"].values()))["key"], "E": next(iter(tE["apps"].values()))["key"]}
            for L in lengths:
                up.configure("primary", latency_ms=cfg["ttfb_ms"], out_tokens=L, stream_chunk_chars=cfg["chunk_chars"],
                             stream_chunk_delay_ms=cfg["chunk_delay_ms"], content=None, usage_mode="report")
                n = cfg["n"] if L == cfg["out_tokens"] else max(4, cfg["n"] // 3)
                tgt = {"direct": (up.base("primary") + "/chat/completions", {"Authorization": "Bearer x", "Content-Type": "application/json"},
                                  lambda i: chat_body("fake", i, stream=True, max_tokens=L, pii=False)),
                       "A": (gw.url + "/v1/chat/completions", key_headers(keys["A"]), lambda i: chat_body("bm-primary", i, stream=True, max_tokens=L, pii=False)),
                       "E": (gw.url + "/v1/chat/completions", key_headers(keys["E"]), lambda i: chat_body("bm-primary", i, stream=True, max_tokens=L, pii=False))}
                for name, (u, h, bf) in tgt.items():
                    aio(collect(u, h, bf, 3, 1))  # warm-up
                    res = aio(collect(u, h, bf, n, 4))
                    ttft = [r["ttft_ms"] for r in res]
                    gl = [np.diff(r["stamps"]) for r in res if len(r["stamps"]) > 1]
                    gaps = np.concatenate(gl) if gl else np.array([])
                    out["cells"][f"{name}|{L}"] = {
                        "target": name, "out_tokens": L, "n": len(res), "ttft_ms": stats.summarize(ttft),
                        "ttft_median_ci": list(stats.bootstrap_ci(ttft, np.median, n_boot=300)),
                        "gap_ms": stats.summarize(gaps), "gaps_sample": [round(float(x), 2) for x in gaps[:5000]],
                        "total_ms": stats.summarize([r["total_ms"] for r in res]),
                        "content_events": stats.summarize([len(r["stamps"]) for r in res]),
                        "mean_chars": float(np.mean([len(r["text"]) for r in res])) if res else None}
            ad.close()
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    cells = res["cells"]
    Ls = sorted({c["out_tokens"] for c in cells.values()})
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, t in enumerate(("direct", "A", "E")):
        y = np.array([cells[f"{t}|{L}"]["ttft_median_ci"][0] for L in Ls])
        lo = [cells[f"{t}|{L}"]["ttft_median_ci"][1] for L in Ls]
        hi = [cells[f"{t}|{L}"]["ttft_median_ci"][2] for L in Ls]
        ax.errorbar(Ls, y, yerr=style.errs(y, lo, hi), marker=MARK[j], ls=LS[j], color=PAL[j + 1], capsize=2,
                    label={"direct": "direct upstream", "A": "gateway A (no output scan)", "E": "gateway E (output PII/terms)"}[t])
    ax.set_xscale("log")
    ax.set_xlabel("response length (output tokens)")
    ax.set_ylabel("time to first chunk (ms)")
    ax.legend()
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e11_ttft", suffix)
    L0 = res["params"]["out_tokens"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    data = [np.maximum(np.array(cells[f"{t}|{L0}"]["gaps_sample"] or [0.01]), 0.01) for t in ("direct", "A", "E")]
    ax.boxplot(data, tick_labels=["direct", "A", "E"], widths=0.5)
    ax.set_yscale("log")
    ax.set_ylabel("inter-chunk gap (ms)")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e11_gaps", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = []
    for k, c in sorted(res["cells"].items(), key=lambda kv: (kv[1]["out_tokens"], kv[1]["target"])):
        rows.append([c["target"], c["out_tokens"], c["n"], tex.ci(*c["ttft_median_ci"], nd=0), c["ttft_ms"]["p95"], c["gap_ms"].get("p50"),
                     c["gap_ms"].get("p95"), c["total_ms"]["p50"]])
    tex.write_table(tabdir / f"tab_e11_streaming{suffix}.tex", ["Target", "Tokens", "N", "TTFT median [CI] (ms)", "TTFT p95", "Gap p50", "Gap p95", "Total p50"], rows,
                    "End-to-end streaming (fake upstream: 50 ms first-byte, 20 ms between 4-character chunks).", "tab:e11-streaming",
                    colfmt="lrrlrrrr", size=r"\scriptsize")
    return [f"tab_e11_streaming{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = ["| target | tokens | n | TTFT p50 | TTFT p95 | gap p50 | gap p95 | total p50 |", "|---|---|---|---|---|---|---|---|"]
    for k, c in sorted(res["cells"].items(), key=lambda kv: (kv[1]["out_tokens"], kv[1]["target"])):
        L.append(f"| {c['target']} | {c['out_tokens']} | {c['n']} | {c['ttft_ms']['p50']:.0f} | {c['ttft_ms']['p95']:.0f} | "
                 f"{c['gap_ms'].get('p50', float('nan')):.1f} | {c['gap_ms'].get('p95', float('nan')):.1f} | {c['total_ms']['p50']:.0f} |")
    return "\n".join(L)
