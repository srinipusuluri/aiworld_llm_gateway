"""E6 response cache: hit rate vs repetition, savings, tenant isolation."""
from __future__ import annotations

import random
import zlib

import numpy as np

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, run_load
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E6"
TITLE = "Response cache: hit rate, savings, tenant isolation"
CAPTIONS = {
    "fig_e6_hitrate": "Observed cache hit rate versus realized workload repetition (1 - distinct/N) for uniform and Zipf request popularity; dashed line is the ideal sequential hit rate. Concurrent identical in-flight requests can both miss, lowering the observed rate.",
    "fig_e6_latency_savings": "Left: median client latency of cache hits and misses (50 ms upstream). Right: upstream calls avoided as a fraction of requests, per workload.",
}


def _draw(n: int, universe: int, dist: str, s: float, seed: int) -> list[int]:
    r = random.Random(seed)
    if universe >= n:
        return list(range(n))
    if dist == "uniform":
        return [r.randrange(universe) for _ in range(n)]
    w = [1 / (i + 1) ** s for i in range(universe)]
    return r.choices(range(universe), weights=w, k=n)


def run(cfg: dict) -> dict:
    out = {"params": cfg, "workloads": [], "isolation": {}}
    with Upstream() as up:
        up.configure("primary", latency_ms=cfg["upstream_ms"])
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e6") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            ta = ad.tenant("cache-a", pii_mode="off", injection=False, output_redaction=False, apps=("app1", "app2"))
            tb = ad.tenant("cache-b", pii_mode="off", injection=False, output_redaction=False)
            ka = [v["key"] for v in ta["apps"].values()]
            kb = next(iter(tb["apps"].values()))["key"]
            url = gw.url + "/v1/chat/completions"
            hdr = ("x-request-id", "x-gateway-cache", "x-gateway-cost-usd")
            wid = 0
            for dist in cfg["dists"]:
                for rep in cfg["repetition"]:
                    n = cfg["n"]
                    universe = max(1, round(n * (1 - rep)))
                    idxs = _draw(n, universe, dist, cfg["zipf_s"], seed=zlib.crc32(f'{dist}|{rep}'.encode()))
                    wid += 1
                    base = wid * 10_000_000  # unique prompt space per workload => cold cache each time
                    seen = set()
                    ideal = 0
                    for x in idxs:
                        ideal += x in seen
                        seen.add(x)
                    up.reset("primary")
                    res = aio(run_load(url, key_headers(ka[0]), lambda i: chat_body("bm-primary", base + idxs[i], temperature=0, pii=False),
                                       n, cfg["conc"], keep_headers=hdr, parse=False))
                    hit = [r for r in res if r.hdr.get("x-gateway-cache") == "hit"]
                    miss = [r for r in res if r.hdr.get("x-gateway-cache") == "miss"]
                    up_n = up.stats("primary")["requests"]
                    cost_miss = [float(r.hdr["x-gateway-cost-usd"]) for r in miss if r.hdr.get("x-gateway-cost-usd")]
                    avg_cost = float(np.mean(cost_miss)) if cost_miss else 0.0
                    out["workloads"].append({
                        "dist": dist, "target_repetition": rep, "universe": universe, "n": n,
                        "realized_repetition": 1 - len(seen) / n, "ideal_hit_rate": ideal / n,
                        "hits": len(hit), "misses": len(miss), "errors": n - len(hit) - len(miss),
                        "hit_rate": stats.wilson(len(hit), n), "upstream_requests": up_n,
                        "upstream_calls_avoided": n - up_n, "cost_saved_usd": avg_cost * len(hit), "cost_if_uncached_usd": avg_cost * n,
                        "hit_latency_ms": stats.summarize([r.lat_ms for r in hit]), "miss_latency_ms": stats.summarize([r.lat_ms for r in miss]),
                    })
            # ---- tenant isolation
            iso = {"trials": cfg["isolation_trials"], "cross_tenant_hits": 0, "control_same_tenant_hits": 0,
                   "same_tenant_other_app_hits": 0, "b_responses_ok": 0}
            base = 900_000_000

            async def isolation():
                import httpx
                async with httpx.AsyncClient(timeout=30) as c:
                    for t in range(cfg["isolation_trials"]):
                        body = chat_body("bm-primary", base + t, temperature=0, pii=False)
                        await c.post(url, content=body, headers=key_headers(ka[0]))  # A populates
                        r2 = await c.post(url, content=body, headers=key_headers(ka[0]))  # A control
                        iso["control_same_tenant_hits"] += r2.headers.get("x-gateway-cache") == "hit"
                        r3 = await c.post(url, content=body, headers=key_headers(ka[1]))  # A, other app
                        iso["same_tenant_other_app_hits"] += r3.headers.get("x-gateway-cache") == "hit"
                        rb = await c.post(url, content=body, headers=key_headers(kb))  # B, same prompt
                        iso["b_responses_ok"] += rb.status_code == 200
                        iso["cross_tenant_hits"] += rb.headers.get("x-gateway-cache") == "hit"
            aio(isolation())
            iso["cross_tenant_hit_rate_ci"] = list(stats.wilson(iso["cross_tenant_hits"], iso["trials"]))
            out["isolation"] = iso
            ad.close()
    out["notes"] = ["Cache is exact-match, keyed by (tenant, model alias, redacted messages, sampling params); only temperature==0 or gateway.cache=true is cacheable.",
                    "Cache scope is the tenant: applications/keys of the same tenant share entries by design (same_tenant_other_app_hits)."]
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    ws = res["workloads"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, dist in enumerate(res["params"]["dists"]):
        w = sorted([x for x in ws if x["dist"] == dist], key=lambda x: x["realized_repetition"])
        xs = [x["realized_repetition"] for x in w]
        y = np.array([x["hit_rate"][0] for x in w])
        ax.errorbar(xs, y, yerr=style.errs(y, [x["hit_rate"][1] for x in w], [x["hit_rate"][2] for x in w]), marker=MARK[j], ls=LS[j],
                    color=PAL[j + 1], capsize=2, label=f"observed, {dist}")
        ax.plot(xs, [x["ideal_hit_rate"] for x in w], ls=":", color=PAL[j + 1], alpha=0.8)
    ax.plot([0, 1], [0, 1], color="gray", lw=0.6)
    ax.set_xlabel("realized repetition ratio (1 - distinct/N)")
    ax.set_ylabel("cache hit rate")
    ax.legend()
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e6_hitrate", suffix)
    fig, (a1, a2) = style.plt.subplots(1, 2, figsize=DOUBLE)
    hl = [x["hit_latency_ms"]["p50"] for x in ws if x["hits"] > 0]
    ml = [x["miss_latency_ms"]["p50"] for x in ws if x["misses"] > 0]
    a1.boxplot([ml, hl], tick_labels=["miss", "hit"], widths=0.5)
    a1.set_ylabel("median latency (ms)")
    for j, dist in enumerate(res["params"]["dists"]):
        w = sorted([x for x in ws if x["dist"] == dist], key=lambda x: x["realized_repetition"])
        a2.plot([x["realized_repetition"] for x in w], [x["upstream_calls_avoided"] / x["n"] for x in w], marker=MARK[j], ls=LS[j], color=PAL[j + 1], label=dist)
    a2.set_xlabel("realized repetition ratio")
    a2.set_ylabel("upstream calls avoided (fraction)")
    a2.legend()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e6_latency_savings", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = [[w["dist"], w["realized_repetition"], tex.ci(*w["hit_rate"], nd=3), w["ideal_hit_rate"], w["hit_latency_ms"].get("p50"),
             w["miss_latency_ms"].get("p50"), w["upstream_calls_avoided"], w["cost_saved_usd"] * 1000] for w in res["workloads"]]
    tex.write_table(tabdir / f"tab_e6_cache{suffix}.tex", ["Dist.", "Repetition", "Hit rate", "Ideal", "Hit p50 (ms)", "Miss p50 (ms)", "Calls avoided", "Saved (m\\$)"],
                    rows, "Cache hit rate and savings by workload (Wilson 95% CI).", "tab:e6-cache", colfmt="lrlrrrrr", size=r"\scriptsize")
    i = res["isolation"]
    tex.write_table(tabdir / f"tab_e6_isolation{suffix}.tex", ["Trials", "Cross-tenant hits", "Control hits", "Same-tenant other-app hits"],
                    [[i["trials"], i["cross_tenant_hits"], i["control_same_tenant_hits"], i["same_tenant_other_app_hits"]]],
                    "Cache tenant-isolation check: identical prompts sent by two tenants.", "tab:e6-isolation", colfmt="rrrr")
    return [f"tab_e6_cache{suffix}.tex", f"tab_e6_isolation{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = ["| dist | realized rep | hit rate | ideal | hit p50 | miss p50 |", "|---|---|---|---|---|---|"]
    for w in res["workloads"]:
        L.append(f"| {w['dist']} | {w['realized_repetition']:.2f} | {w['hit_rate'][0]:.3f} | {w['ideal_hit_rate']:.3f} | "
                 f"{w['hit_latency_ms'].get('p50', float('nan')):.1f} | {w['miss_latency_ms'].get('p50', float('nan')):.1f} |")
    L.append(f"\nIsolation: {res['isolation']}")
    return "\n".join(L)
