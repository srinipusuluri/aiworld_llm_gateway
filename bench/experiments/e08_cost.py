"""E8 cost accounting: gateway-reported cost vs ground truth from upstream usage and registry prices."""
from __future__ import annotations

import asyncio
import json
import random

import httpx
import numpy as np

from common import stats, tex
from common.client import PRICE_PRIMARY, Admin, aio, key_headers, run_load, stream_once
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, PAL, SINGLE

NAME = "E8"
TITLE = "Cost accounting accuracy"
CAPTIONS = {
    "fig_e8_cost_error": "Cost-accounting error against ground truth computed from upstream-reported token usage and registry prices. Left: absolute error (USD, log scale) when the provider reports usage (non-streaming and streaming). Right: relative error of the gateway estimate when the provider omits usage (heuristic ~chars/4 against a synthetic 1.3 tokens/word upstream tokenizer; indicates sensitivity, not tokenizer accuracy).",
}


def body_for(i: int, rnd: random.Random, stream: bool) -> bytes:
    words = rnd.randint(5, 250)
    text = f"REQ-{i} " + " ".join(rnd.choice(["alpha", "beta", "gamma", "delta", "report", "invoice", "plan"]) for _ in range(words))
    b = {"model": "bm-primary", "messages": [{"role": "user", "content": text}], "max_tokens": rnd.randint(4, 300)}
    if stream:
        b["stream"] = True
        b["stream_options"] = {"include_usage": True}
    return json.dumps(b).encode()


def truth(rec: dict) -> float:
    return rec["prompt_tokens"] / 1000 * PRICE_PRIMARY[0] + rec["completion_tokens"] / 1000 * PRICE_PRIMARY[1]


def err_stats(rows: list[tuple[float, float]]) -> dict:
    if not rows:
        return {"n": 0}
    t = np.array([r[0] for r in rows])
    g = np.array([r[1] for r in rows])
    ae = np.abs(g - t)
    re_ = np.where(t > 0, ae / np.where(t > 0, t, 1), np.nan)
    signed = np.where(t > 0, (g - t) / np.where(t > 0, t, 1), np.nan)
    return {"n": len(rows), "max_abs_err_usd": float(ae.max()), "mean_abs_err_usd": float(ae.mean()),
            "max_rel_err": float(np.nanmax(re_)) if np.isfinite(re_).any() else None,
            "mean_rel_err": float(np.nanmean(re_)) if np.isfinite(re_).any() else None,
            "p95_rel_err": float(np.nanpercentile(re_, 95)) if np.isfinite(re_).any() else None,
            "mean_signed_rel_err": float(np.nanmean(signed)) if np.isfinite(signed).any() else None,
            "sum_truth_usd": float(t.sum()), "sum_gateway_usd": float(g.sum()),
            "sum_rel_err": float((g.sum() - t.sum()) / t.sum()) if t.sum() > 0 else None,
            "exact_within_1e-6": int((ae <= 1e-6).sum()), "abs_err": [float(x) for x in ae], "rel_err": [None if not np.isfinite(x) else float(x) for x in re_]}


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg}
    rnd = random.Random(8)
    with Upstream() as up:
        up.configure("primary", latency_ms=2, out_tokens=100000)
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e8") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            t = ad.tenant("e8", pii_mode="off", injection=False, output_redaction=False)
            key = next(iter(t["apps"].values()))["key"]
            url = gw.url + "/v1/chat/completions"
            specs = [("nonstream_usage", cfg["n_nonstream"], False, "report", 0),
                     ("stream_usage", cfg["n_stream_usage"], True, "report", 10_000_000),
                     ("stream_no_usage", cfg["n_stream_nousage"], True, "omit", 20_000_000),
                     ("nonstream_no_usage", max(20, cfg["n_nonstream"] // 5), False, "omit", 30_000_000)]
            modes = {}
            for name, n, stream, um, base in specs:
                up.configure("primary", usage_mode=um)
                up.reset("primary")
                bodies = [body_for(base + i, rnd, stream) for i in range(n)]
                reported: dict[int, float] = {}
                if not stream:
                    res = aio(run_load(url, key_headers(key), lambda i: bodies[i], n, 8, parse=True))
                    for k, r in enumerate(res):
                        if r.status == 200 and r.body:
                            reported[base + r.i] = r.body["gateway"]["cost_usd"]
                else:
                    async def go():
                        async with httpx.AsyncClient(timeout=60) as c:
                            sem = asyncio.Semaphore(8)

                            async def one(i):
                                async with sem:
                                    r = await stream_once(c, url, key_headers(key), bodies[i])
                                    if r["status"] == 200 and r["gateway"]:
                                        reported[base + i] = r["gateway"]["cost_usd"]
                            await asyncio.gather(*[one(i) for i in range(n)])
                    aio(go())
                recs = {int(r["tag"]): r for r in up.stats("primary", records=True)["records"] if r["tag"]}
                rows = [(truth(recs[k]), v) for k, v in reported.items() if k in recs]
                modes[name] = err_stats(rows)
                modes[name]["requests"] = n
                modes[name]["completed"] = len(reported)
            out["modes"] = modes
            # aggregate: logged cost totals vs ground truth over all requests
            s = ad.ok("GET", "/admin/usage/summary", params={"group_by": "model", "tenant_id": "e8"})
            out["usage_summary_total_cost_usd"] = s["totals"]["cost_usd"]
            out["usage_summary_requests"] = s["totals"]["requests"]
            out["sum_gateway_reported_usd"] = sum(m["sum_gateway_usd"] for m in modes.values() if m["n"])
            ad.close()
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    m = res["modes"]
    fig, (a1, a2) = style.plt.subplots(1, 2, figsize=DOUBLE)
    names = ["nonstream_usage", "stream_usage"]
    data = [np.maximum(np.array(m[n]["abs_err"]), 1e-12) for n in names if m[n]["n"]]
    a1.boxplot(data, tick_labels=[n.replace("_", "\n") for n in names if m[n]["n"]], widths=0.5)
    a1.set_yscale("log")
    a1.set_ylabel("absolute cost error (USD)")
    a1.axhline(5e-7, color="gray", ls=":", lw=0.8)
    a1.text(0.55, 6e-7, "6-decimal rounding bound", fontsize=6)
    names2 = ["stream_no_usage", "nonstream_no_usage"]
    d2 = [np.array([x for x in m[n]["rel_err"] if x is not None]) for n in names2 if m[n]["n"]]
    names2 = [n for n in names2 if m[n]["n"]]
    a2.boxplot(d2, tick_labels=[n.replace("_", "\n") for n in names2 if m[n]["n"]], widths=0.4)
    a2.set_ylabel("relative cost error (estimate vs truth)")
    fig.tight_layout()
    return style.save(fig, figdir, "fig_e8_cost_error", suffix)


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = []
    for name, m in res["modes"].items():
        if not m["n"]:
            continue
        rows.append([name, m["n"], m["max_abs_err_usd"] * 1e6, m["max_rel_err"], m["mean_rel_err"], m["sum_rel_err"]])
    tex.write_table(tabdir / f"tab_e8_cost{suffix}.tex", ["Mode", "N", "Max abs err (u\\$)", "Max rel err", "Mean rel err", "Total rel err"], rows,
                    "Gateway-reported cost versus ground truth (upstream usage x registry prices).", "tab:e8-cost", colfmt="lrrrrr", size=r"\scriptsize")
    return [f"tab_e8_cost{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = ["| mode | n | max abs err (USD) | max rel err | mean signed rel err | total rel err |", "|---|---|---|---|---|---|"]
    for name, m in res["modes"].items():
        if m["n"]:
            L.append(f"| {name} | {m['n']} | {m['max_abs_err_usd']:.2e} | {m['max_rel_err']} | {m['mean_signed_rel_err']} | {m['sum_rel_err']} |")
    L.append(f"\nusage summary total cost {res['usage_summary_total_cost_usd']} USD over {res['usage_summary_requests']} requests; gateway-reported sum {res['sum_gateway_reported_usd']:.6f}")
    return "\n".join(L)
