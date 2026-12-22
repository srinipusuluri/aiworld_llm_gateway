"""E5 resilience: fault injection on the primary upstream; fallback and circuit breaker."""
from __future__ import annotations

import asyncio
import time
import zlib

import httpx
import numpy as np

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, run_load
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E5"
TITLE = "Resilience: fallback and circuit breaker under fault injection"
MODES = {"no_fallback": "(i) no fallback", "fallback": "(ii) fallback, breaker-free", "fallback_breaker": "(iii) fallback + breaker"}
CAPTIONS = {
    "fig_e5_success": "Request success rate (Wilson 95% CI) versus primary-upstream failure probability for (i) no fallback, (ii) fallback without breaker influence, (iii) fallback with circuit breaker. Secondary upstream is healthy.",
    "fig_e5_latency": "p95 request latency (bootstrap 95% CI) versus primary failure probability for the three resilience modes.",
    "fig_e5_wasted": "Wasted (failed) upstream attempts per request versus primary failure probability; the circuit breaker removes attempts to a failing primary.",
    "fig_e5_breaker_timeline": "Circuit-breaker timeline through an outage and recovery (10 req/s). Top: breaker state of the primary model. Bottom: requests per second served by primary, served by secondary, and failed; outage period shaded.",
}


def _pool_models(ad: Admin, tag: str, n: int) -> None:
    for i in range(n):
        ad.model(f"{tag}-{i}", "openai", f"{tag}-model-{i}")
        ad.route(f"{tag}-r{i}", [f"{tag}-{i}", "bm-secondary"])


def _body_pool(tag: str, per: int, fallback: bool):
    return lambda i: chat_body(f"{tag}-r{i // per}", i, gateway={"fallback": fallback})


def _summ(res, up_before, up_after, n):
    ok = [r.lat_ms for r in res if r.status == 200]
    allv = [r.lat_ms for r in res]
    k = len(ok)
    att = ((up_after["pri"]["requests"] - up_before["pri"]["requests"]) + (up_after["sec"]["requests"] - up_before["sec"]["requests"]))
    wasted = ((up_after["pri"]["failed"] + up_after["pri"]["hung"]) - (up_before["pri"]["failed"] + up_before["pri"]["hung"]) +
              (up_after["sec"]["failed"] + up_after["sec"]["hung"]) - (up_before["sec"]["failed"] + up_before["sec"]["hung"]))
    p95 = stats.bootstrap_ci(allv, lambda x: np.percentile(x, 95), n_boot=300) if allv else (float("nan"),) * 3
    return {"n": len(res), "success": k, "success_rate": stats.wilson(k, len(res)), "p95_ms_all": list(p95),
            "p50_ms_all": stats.pct(allv, 50), "p95_ms_success": stats.pct(ok, 95) if ok else None,
            "attempts_per_request": att / max(1, len(res)), "wasted_attempts_per_request": wasted / max(1, len(res)),
            "primary_attempts_per_request": (up_after["pri"]["requests"] - up_before["pri"]["requests"]) / max(1, len(res))}


def _snap(up):
    return {"pri": up.stats("primary"), "sec": up.stats("secondary")}


def run_scenario(gw, ad, up, key, cfg, p, label_cfg, tagbase: str, kind: str) -> dict:
    """kind: 'fail' (503) or 'hang' (timeouts)."""
    out = {}
    n = cfg["n_per_cell"] if kind == "fail" else cfg["timeout_n"]
    per = cfg["pool_per_model"]
    for mode in MODES:
        up.configure("secondary", latency_ms=cfg["upstream_ms"], fail_p=0.0, hang_p=0.0)
        if kind == "fail":
            up.configure("primary", latency_ms=cfg["upstream_ms"], fail_p=p, hang_p=0.0, seed=zlib.crc32(f'{tagbase}|{mode}'.encode()))
        else:
            up.configure("primary", latency_ms=cfg["upstream_ms"], fail_p=0.0, hang_p=p, hang_s=3.0, seed=zlib.crc32(f'{tagbase}|{mode}'.encode()))
        up.reset("primary")
        up.reset("secondary")
        before = _snap(up)
        if mode == "fallback_breaker":
            # fresh model per cell so earlier cells cannot leave breaker state behind
            m = f"{tagbase}-brk"
            ad.model(m, "openai", f"{m}-id")
            ad.route(f"{m}-r", [m, "bm-secondary"])
            res = aio(run_load(gw.url + "/v1/chat/completions", key_headers(key),
                               lambda i: chat_body(f"{m}-r", i), n, cfg["conc"], parse=True, rate=cfg.get("rate", 10.0) if False else 20.0))
        else:
            fb = mode == "fallback"
            nm = (n // per) * per
            res = aio(run_load(gw.url + "/v1/chat/completions", key_headers(key), _body_pool(tagbase, per, fb), nm, cfg["conc"],
                               parse=True))
        # let hung upstream requests finish counting before the snapshot
        if kind == "hang":
            time.sleep(0.2)
        out[mode] = _summ(res, before, _snap(up), n)
    return out


async def _timeline(gw, ad_h, up, key, tl, upstream_ms):
    base = gw.url
    res = []
    polls = []
    stop = asyncio.Event()
    t0 = time.perf_counter()

    async def poller(c):
        while not stop.is_set():
            t = time.perf_counter() - t0
            try:
                r = await c.get(base + "/admin/models", headers=ad_h)
                st = next((m["circuit_state"] for m in r.json() if m["alias"] == "tl-primary"), None)
                s = (await c.get(up.url + "/_stats/primary")).json()
                polls.append({"t": t, "state": st, "primary_received": s["requests"], "primary_failed": s["failed"]})
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.25)

    async def sender(c):
        total = tl["healthy_s"] + tl["outage_s"] + tl["recovery_s"]
        n = int(total * tl["rate"])
        sem = asyncio.Semaphore(64)
        tasks = []

        async def one(i):
            async with sem:
                ts = time.perf_counter() - t0
                try:
                    r = await c.post(base + "/v1/chat/completions", content=chat_body("tl-route", i), headers=key_headers(key))
                    j = r.json() if r.status_code == 200 else {}
                    g = j.get("gateway", {})
                    res.append({"t": ts, "status": r.status_code, "lat_ms": (time.perf_counter() - t0 - ts) * 1000,
                                "provider": g.get("provider"), "attempts": g.get("attempts"), "fallback": g.get("fallback_used")})
                except Exception:  # noqa: BLE001
                    res.append({"t": ts, "status": -1, "lat_ms": None, "provider": None, "attempts": None})

        for i in range(n):
            target = t0 + i / tl["rate"]
            d = target - time.perf_counter()
            if d > 0:
                await asyncio.sleep(d)
            tm = time.perf_counter() - t0
            if abs(tm - tl["healthy_s"]) < 1.0 / tl["rate"]:
                up.configure("primary", fail_p=1.0)  # outage starts
            if abs(tm - (tl["healthy_s"] + tl["outage_s"])) < 1.0 / tl["rate"]:
                up.configure("primary", fail_p=0.0)  # recovery
            tasks.append(asyncio.create_task(one(i)))
        await asyncio.gather(*tasks)

    async with httpx.AsyncClient(timeout=60) as c:
        pt = asyncio.create_task(poller(c))
        await sender(c)
        stop.set()
        await pt
    return res, polls


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg, "fail_sweep": {}, "timeout_sweep": {}}
    with Upstream() as up:
        # --- failure-probability sweep (5xx)
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e5a") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            t = ad.tenant("e5", pii_mode="off", injection=False, output_redaction=False)
            key = next(iter(t["apps"].values()))["key"]
            for pi, p in enumerate(cfg["p_fail"]):
                tag = f"pf{pi}"
                _pool_models(ad, tag, cfg["pool_models"])
                out["fail_sweep"][str(p)] = run_scenario(gw, ad, up, key, cfg, p, cfg, tag, "fail")
            # --- breaker timeline
            up.configure("primary", fail_p=0.0, hang_p=0.0, latency_ms=cfg["upstream_ms"])
            up.configure("secondary", fail_p=0.0, hang_p=0.0, latency_ms=cfg["upstream_ms"])
            ad.model("tl-primary", "openai", "tl-primary-id")
            ad.route("tl-route", ["tl-primary", "bm-secondary"])
            tl = cfg["timeline"]
            res, polls = aio(_timeline(gw, ad.h, up, key, tl, cfg["upstream_ms"]))
            out["timeline"] = {"params": tl, "requests": res, "polls": polls}
            ad.close()
        # --- timeout behaviour (hung primary), provider timeout 1 s
        with Gateway(up, env={"LIMITS_ENABLED": "false", "PROVIDER_TIMEOUT_S": cfg["provider_timeout_s"]}, tag="e5b") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            t = ad.tenant("e5t", pii_mode="off", injection=False, output_redaction=False)
            key = next(iter(t["apps"].values()))["key"]
            _pool_models(ad, "to", cfg["pool_models"])
            out["timeout_sweep"][str(cfg["timeout_p"])] = run_scenario(gw, ad, up, key, cfg, cfg["timeout_p"], cfg, "to", "hang")
            ad.close()
    out["notes"] = [
        "(i)/(ii) use a pool of distinct model ids, each receiving <=4 requests, so <5 failures can accumulate and the breaker (threshold 5 failures/60 s) never opens: this isolates the effect of fallback itself.",
        "(iii) uses one fresh model per cell with paced traffic (20 req/s) so breaker open/half-open/closed dynamics apply (open time 30 s, fixed in code).",
        "wasted attempts = upstream calls that failed or hung, per client request, from upstream counters.",
    ]
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    ps = [float(p) for p in res["fail_sweep"]]
    keys = list(res["fail_sweep"])
    out = []
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, m in enumerate(MODES):
        y = np.array([res["fail_sweep"][k][m]["success_rate"][0] for k in keys])
        lo = [res["fail_sweep"][k][m]["success_rate"][1] for k in keys]
        hi = [res["fail_sweep"][k][m]["success_rate"][2] for k in keys]
        ax.errorbar(np.array(ps) * 100 + (j - 1) * 0.8, y, yerr=style.errs(y, lo, hi), marker=MARK[j], ls=LS[j], color=PAL[j + 1], capsize=2, label=MODES[m])
    ax.set_xlabel("primary failure probability (%)")
    ax.set_ylabel("request success rate")
    ax.set_ylim(-0.02, 1.05)
    ax.legend(loc="lower left")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e5_success", suffix)
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, m in enumerate(MODES):
        y = np.array([res["fail_sweep"][k][m]["p95_ms_all"][0] for k in keys])
        lo = [res["fail_sweep"][k][m]["p95_ms_all"][1] for k in keys]
        hi = [res["fail_sweep"][k][m]["p95_ms_all"][2] for k in keys]
        ax.errorbar(np.array(ps) * 100 + (j - 1) * 0.8, y, yerr=style.errs(y, lo, hi), marker=MARK[j], ls=LS[j], color=PAL[j + 1], capsize=2, label=MODES[m])
    ax.set_xlabel("primary failure probability (%)")
    ax.set_ylabel("p95 latency (ms)")
    ax.legend()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e5_latency", suffix)
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, m in enumerate(MODES):
        ax.plot(np.array(ps) * 100, [res["fail_sweep"][k][m]["wasted_attempts_per_request"] for k in keys], marker=MARK[j], ls=LS[j],
                color=PAL[j + 1], label=MODES[m])
    ax.set_xlabel("primary failure probability (%)")
    ax.set_ylabel("wasted attempts per request")
    ax.legend()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e5_wasted", suffix)
    # timeline
    tl = res["timeline"]
    polls, reqs = tl["polls"], tl["requests"]
    p = tl["params"]
    fig, (a1, a2) = style.plt.subplots(2, 1, figsize=(7.1, 4.0), sharex=True, gridspec_kw={"height_ratios": [1, 2]})
    lv = {"closed": 0, "half_open": 1, "open": 2}
    t = [q["t"] for q in polls if q["state"]]
    s = [lv[q["state"]] for q in polls if q["state"]]
    a1.step(t, s, where="post", color=PAL[0])
    a1.set_yticks([0, 1, 2])
    a1.set_yticklabels(["closed", "half-open", "open"])
    a1.set_ylabel("breaker state")
    tmax = p["healthy_s"] + p["outage_s"] + p["recovery_s"]
    bins = np.arange(0, tmax + 1, 1.0)
    prim = np.histogram([r["t"] for r in reqs if r["status"] == 200 and r["provider"] == "openai"], bins)[0]
    sec = np.histogram([r["t"] for r in reqs if r["status"] == 200 and r["provider"] == "ollama"], bins)[0]
    bad = np.histogram([r["t"] for r in reqs if r["status"] != 200], bins)[0]
    a2.step(bins[:-1], prim, where="post", color=PAL[2], ls=LS[0], label="served by primary")
    a2.step(bins[:-1], sec, where="post", color=PAL[1], ls=LS[1], label="served by secondary (fallback)")
    a2.step(bins[:-1], bad, where="post", color=PAL[3], ls=LS[2], label="failed")
    if polls:
        pt = np.array([q["t"] for q in polls])
        pr = np.array([q["primary_received"] for q in polls], float)
        rate = np.diff(pr) / np.maximum(np.diff(pt), 1e-6)
        a2.plot(pt[1:], rate, color="gray", lw=0.7, ls=":", label="primary upstream calls (incl. failed)")
    for a in (a1, a2):
        a.axvspan(p["healthy_s"], p["healthy_s"] + p["outage_s"], color="0.85", alpha=0.7, lw=0)
    a2.set_xlabel("time (s)")
    a2.set_ylabel("requests / s")
    a2.legend(fontsize=6, ncol=2)
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e5_breaker_timeline", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = []
    for k, d in res["fail_sweep"].items():
        for m in MODES:
            c = d[m]
            rows.append([f"{float(k) * 100:.0f}%", MODES[m], c["n"], tex.ci(*c["success_rate"], nd=3), tex.ci(*c["p95_ms_all"], nd=0),
                         c["attempts_per_request"], c["wasted_attempts_per_request"]])
    for k, d in res["timeout_sweep"].items():
        for m in MODES:
            c = d[m]
            rows.append([f"timeout {float(k) * 100:.0f}%", MODES[m], c["n"], tex.ci(*c["success_rate"], nd=3), tex.ci(*c["p95_ms_all"], nd=0),
                         c["attempts_per_request"], c["wasted_attempts_per_request"]])
    tex.write_table(tabdir / f"tab_e5_resilience{suffix}.tex", ["Fault", "Mode", "N", "Success rate", "p95 (ms)", "Attempts/req", "Wasted/req"], rows,
                    "Resilience under fault injection on the primary upstream (Wilson / bootstrap 95% CI).", "tab:e5-resilience",
                    colfmt="llrllrr", size=r"\scriptsize")
    return [f"tab_e5_resilience{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = ["| fault | mode | success | p95 ms | attempts/req | wasted/req |", "|---|---|---|---|---|---|"]
    for sweep in ("fail_sweep", "timeout_sweep"):
        for k, d in res[sweep].items():
            for m in MODES:
                c = d[m]
                L.append(f"| {sweep[:4]} p={k} | {m} | {c['success_rate'][0]:.3f} | {c['p95_ms_all'][0]:.0f} | {c['attempts_per_request']:.2f} | {c['wasted_attempts_per_request']:.2f} |")
    tl = res["timeline"]
    st = [q["state"] for q in tl["polls"] if q["state"]]
    seq = [s for i, s in enumerate(st) if i == 0 or s != st[i - 1]]
    L.append(f"\nbreaker state sequence in timeline: {' -> '.join(seq)}")
    return "\n".join(L)
