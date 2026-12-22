"""E1 gateway overhead: latency through the gateway vs direct to the fake upstream."""
from __future__ import annotations

import random
import statistics

import numpy as np

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, run_load
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E1"
TITLE = "Gateway overhead vs direct upstream"
CAPTIONS = {
    "fig_e1_overhead_p50": "Median added latency of the gateway (gateway minus direct, same client) for feature configurations A-E at three fake-upstream latencies. Error bars: bootstrap 95% CI. Left: one client; right: 16 concurrent clients.",
    "fig_e1_overhead_tail": "Added latency percentiles (p50/p95/p99) per configuration at 50 ms upstream latency (log scale).",
    "fig_e1_stage_breakdown": "Mean per-stage span durations reported in the request log (seven largest stages) per configuration, 50 ms upstream, one client.",
}
CONFIGS = {
    "A": "minimal (auth+route, no guardrails, limits off)",
    "B": "A + PII redaction (in/out)",
    "C": "B + injection + moderation + blocked terms",
    "D": "C + limits/quotas (calls, TPM, spend, concurrency)",
    "E": "D + per-user quotas, run tracking, cache path, daily budget (RAG off)",
}
MOD = {"enabled": True, "block_categories": ["violence", "self_harm", "credential_theft"],
       "flag_categories": ["hate", "sexual", "illegal_activity"]}
TERMS = ["forbidden-term-a", "forbidden-term-b", "forbidden-term-c", "internal-only-x", "do-not-send-y",
         "secret-project-z", "classified-w", "embargoed-v"]


def provision(ad_nolim: Admin, ad_lim: Admin) -> dict:
    ad_nolim.standard_models()
    ad_lim.standard_models()
    out = {}
    specs = {
        "A": dict(pii_mode="off", injection=False, output_redaction=False),
        "B": dict(pii_mode="redact", injection=False, output_redaction=True),
        "C": dict(pii_mode="redact", injection=True, output_redaction=True, moderation=MOD, blocked_terms=TERMS),
    }
    for c, kw in specs.items():
        t = ad_nolim.tenant(f"e1-{c.lower()}", **kw)
        out[c] = ("nolim", next(iter(t["apps"].values())))
    for c in ("D", "E"):
        kw = dict(pii_mode="redact", injection=True, output_redaction=True, moderation=MOD, blocked_terms=TERMS)
        if c == "E":
            kw["daily_tokens"] = 10**9
        t = ad_lim.tenant(f"e1-{c.lower()}", **kw)
        app = next(iter(t["apps"].values()))
        tid = f"e1-{c.lower()}"
        big = dict(calls_per_minute=10**7, calls_per_hour=10**8, calls_per_day=10**9, tokens_per_minute=10**9,
                   spend_per_day_usd=10**6, max_concurrent=256)
        ad_lim.limit_policy(tid, "tenant", tid, **big)
        ad_lim.limit_policy(tid, "app", app["app"], **big)
        if c == "E":
            ad_lim.limit_policy(tid, "key", app["key_id"], calls_per_minute=10**7, user_calls_per_minute=10**7,
                                user_tokens_per_minute=10**9, max_concurrent=256)
        out[c] = ("lim", app)
    return out


def body_fn_for(cfg_name: str):
    if cfg_name == "E":
        return lambda i: chat_body("bm-primary", i, temperature=0, user=f"u{i % 50}",
                                   gateway={"run_id": f"run{i // 10}"})
    return lambda i: chat_body("bm-primary", i)


def run(cfg: dict) -> dict:
    rnd = random.Random(1)
    cells: dict = {}
    stage_data: dict = {}
    with Upstream() as up:
        up.configure("primary", jitter_ms=0.0)
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e1n") as gn, \
                Gateway(up, env={"LIMITS_ENABLED": "true"}, tag="e1l") as gl:
            adn = Admin(gn.url, gn.admin_user, gn.admin_pass)
            adl = Admin(gl.url, gl.admin_user, gl.admin_pass)
            prov = provision(adn, adl)
            gws = {"nolim": gn, "lim": gl}
            ads = {"nolim": adn, "lim": adl}
            names = list(CONFIGS)
            idx = {n: 0 for n in names + ["direct"]}  # unique prompt index per target
            for lat in cfg["lat_ms"]:
                up.configure("primary", latency_ms=lat)
                for conc in cfg["concurrency"]:
                    key = (lat, conc)
                    data = {n: [] for n in names + ["direct"]}
                    errs = {n: 0 for n in names + ["direct"]}
                    # warm-up (discarded)
                    for n in names:
                        which, app = prov[n]
                        aio(run_load(gws[which].url + "/v1/chat/completions", key_headers(app["key"]),
                                     body_fn_for(n), cfg["warmup"], conc, start_index=10**6 + idx[n]))
                        idx[n] += cfg["warmup"]
                    aio(run_load(up.base("primary") + "/chat/completions", {"Authorization": "Bearer x",
                                 "Content-Type": "application/json"}, lambda i: chat_body("fake", i),
                                 cfg["warmup"], conc))
                    reps_q = {n: {"p50": [], "p95": [], "p99": []} for n in names + ["direct"]}
                    for rep in range(cfg["reps"]):
                        order = names + ["direct"]
                        rnd.shuffle(order)
                        for n in order:
                            if n == "direct":
                                res = aio(run_load(up.base("primary") + "/chat/completions",
                                                   {"Authorization": "Bearer x", "Content-Type": "application/json"},
                                                   lambda i: chat_body("fake", i), cfg["batch"], conc,
                                                   start_index=idx[n]))
                            else:
                                which, app = prov[n]
                                res = aio(run_load(gws[which].url + "/v1/chat/completions",
                                                   key_headers(app["key"]), body_fn_for(n), cfg["batch"], conc,
                                                   start_index=idx[n]))
                            idx[n] += cfg["batch"]
                            good = [r.lat_ms for r in res if r.status == 200]
                            errs[n] += len(res) - len(good)
                            data[n].append(good)
                            for q in (50, 95, 99):
                                reps_q[n][f"p{q}"].append(stats.pct(good, q) if good else float("nan"))
                    d_all = np.concatenate([np.array(x) for x in data["direct"]]) if data["direct"] else np.array([])
                    for n in names:
                        g_all = np.concatenate([np.array(x) for x in data[n]])
                        added, added_t = {}, {}
                        for q in (50, 95, 99):
                            e, lo, hi = stats.diff_quantile_ci(g_all, d_all, q, n_boot=300)
                            added[f"p{q}"] = {"est": e, "ci95": [lo, hi]}
                            per_rep = [a - b for a, b in zip(reps_q[n][f"p{q}"], reps_q["direct"][f"p{q}"])]
                            m, tlo, thi = stats.t_ci(per_rep)
                            added_t[f"p{q}"] = {"est": m, "ci95": [tlo, thi]}
                        cells[f"{n}|{lat}|{conc}"] = {
                            "config": n, "upstream_ms": lat, "concurrency": conc, "n": int(g_all.size),
                            "reps": cfg["reps"], "errors": errs[n], "gateway": stats.summarize(g_all),
                            "direct": stats.summarize(d_all), "added_ms": added, "added_ms_rep_t": added_t,
                            "lat_ms_gateway": [round(float(x), 3) for x in g_all],
                        }
                    cells[f"direct|{lat}|{conc}"] = {"config": "direct", "upstream_ms": lat, "concurrency": conc,
                                                    "n": int(d_all.size), "errors": errs["direct"],
                                                    "summary": stats.summarize(d_all)}
            # --- per-stage breakdown from request-log spans (upstream 50 ms, c=1)
            up.configure("primary", latency_ms=50)
            for n in names:
                which, app = prov[n]
                res = aio(run_load(gws[which].url + "/v1/chat/completions", key_headers(app["key"]),
                                   body_fn_for(n), cfg["span_samples"], 1, start_index=2 * 10**6))
                tid = f"e1-{n.lower()}"
                spans: dict[str, list[float]] = {}
                prov_ms, tot_ms, cli_ms = [], [], []
                for r in res:
                    if r.status != 200 or not r.rid:
                        continue
                    d = ads[which].log_detail(r.rid, tid)
                    if not d:
                        continue
                    cli_ms.append(r.lat_ms)
                    tot_ms.append(d.get("latency_ms", 0))
                    prov_ms.append(sum(a["latency_ms"] for a in d.get("attempts", [])))
                    for s in d.get("spans", []):
                        spans.setdefault(s["name"], []).append(s["duration_ms"])
                stage_data[n] = {
                    "n": len(cli_ms), "client_mean_ms": statistics.fmean(cli_ms) if cli_ms else None,
                    "server_latency_mean_ms": statistics.fmean(tot_ms) if tot_ms else None,
                    "provider_attempt_mean_ms": statistics.fmean(prov_ms) if prov_ms else None,
                    "spans": {k: {"mean_ms": statistics.fmean(v), "p95_ms": stats.pct(v, 95), "n": len(v)}
                              for k, v in spans.items()},
                }
            adn.close()
            adl.close()
    return {"params": cfg, "configs": CONFIGS, "cells": cells, "stages": stage_data,
            "notes": ["A-C run on a gateway with LIMITS_ENABLED=false; D,E on a second instance with limits on.",
                      "Each prompt is unique (no cache hits, no loop-guard trips) and carries an e-mail and a phone number.",
                      "Added latency = quantile(gateway) - quantile(direct) on the same client, interleaved batches."]}


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    cells = res["cells"]
    lats = res["params"]["lat_ms"]
    concs = res["params"]["concurrency"]
    names = list(CONFIGS)
    out = []
    # Fig: added p50/p95 vs config per upstream latency (grouped bars), one panel per concurrency
    fig, axes = style.plt.subplots(1, len(concs), figsize=DOUBLE, sharey=False)
    axes = np.atleast_1d(axes)
    for ax, conc in zip(axes, concs):
        w = 0.8 / len(lats)
        for j, lat in enumerate(lats):
            ys, lo, hi = [], [], []
            for n in names:
                c = cells.get(f"{n}|{lat}|{conc}")
                e = c["added_ms"]["p50"] if c else {"est": np.nan, "ci95": [np.nan, np.nan]}
                ys.append(e["est"])
                lo.append(e["est"] - e["ci95"][0])
                hi.append(e["ci95"][1] - e["est"])
            x = np.arange(len(names)) + (j - (len(lats) - 1) / 2) * w
            ax.bar(x, ys, w, yerr=[lo, hi], color=PAL[j + 1], hatch=style.HATCH[j], edgecolor="black",
                   linewidth=0.4, capsize=1.5, error_kw={"linewidth": 0.6}, label=f"upstream {lat} ms")
        ax.set_xticks(range(len(names)))
        ax.set_xticklabels(names)
        ax.set_xlabel("feature configuration")
        ax.set_ylabel("added latency, median (ms)")
        ax.set_title(f"client concurrency {conc}")
    axes[0].legend(loc="upper left")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e1_overhead_p50", suffix)
    # Fig: tail (p50/p95/p99) for config E and A at 50 ms
    fig, axes = style.plt.subplots(1, len(concs), figsize=DOUBLE, sharey=False)
    axes = np.atleast_1d(axes)
    qs = ["p50", "p95", "p99"]
    for ax, conc in zip(axes, concs):
        for j, n in enumerate(names):
            ys = []
            for q in qs:
                c = cells.get(f"{n}|50|{conc}") or cells.get(f"{n}|{lats[0]}|{conc}")
                ys.append(c["added_ms"][q]["est"] if c else np.nan)
            ax.plot(range(3), ys, marker=MARK[j], ls=LS[j], color=PAL[j], label=f"{n}")
        ax.set_xticks(range(3))
        ax.set_xticklabels(["p50", "p95", "p99"])
        ax.set_ylabel("added latency (ms)")
        ax.set_title(f"upstream 50 ms, concurrency {conc}")
        ax.set_yscale("log")
    axes[0].legend(ncol=2, title="config")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e1_overhead_tail", suffix)
    # Fig: stage breakdown stacked
    st = res["stages"]
    stage_names = sorted({s for n in st for s in st[n]["spans"]},
                         key=lambda s: -max(st[n]["spans"].get(s, {"mean_ms": 0})["mean_ms"] for n in st))
    top = stage_names[:7]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    bottom = np.zeros(len(names))
    for j, s in enumerate(top):
        v = np.array([st[n]["spans"].get(s, {"mean_ms": 0.0})["mean_ms"] if n in st else 0 for n in names])
        ax.bar(range(len(names)), v, bottom=bottom, color=PAL[j % len(PAL)], hatch=style.HATCH[j % 8],
               edgecolor="black", linewidth=0.3, label=s)
        bottom += v
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels(names)
    ax.set_xlabel("feature configuration")
    ax.set_ylabel("mean span duration (ms)")
    ax.legend(fontsize=5.5, ncol=2, loc="upper left")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e1_stage_breakdown", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    cells = res["cells"]
    rows = []
    for key, c in sorted(cells.items(), key=lambda kv: (kv[1]["upstream_ms"], kv[1]["concurrency"], kv[1]["config"])):
        if c["config"] == "direct":
            continue
        a = c["added_ms"]
        rows.append([c["upstream_ms"], c["concurrency"], c["config"], c["n"],
                     tex.ci(a["p50"]["est"], *a["p50"]["ci95"]), tex.ci(a["p95"]["est"], *a["p95"]["ci95"]),
                     tex.ci(a["p99"]["est"], *a["p99"]["ci95"])])
    tex.write_table(tabdir / f"tab_e1_overhead{suffix}.tex",
                    ["Upstream (ms)", "Conc.", "Config", "N", "p50 added (ms)", "p95 added (ms)", "p99 added (ms)"], rows,
                    "Added latency of the gateway relative to a direct call to the same fake upstream (bootstrap 95% CI).",
                    "tab:e1-overhead", colfmt="rrlrlll", size=r"\scriptsize")
    st = res["stages"]
    names = sorted({s for n in st for s in st[n]["spans"]})
    rows = [[s] + [st[n]["spans"].get(s, {}).get("mean_ms") for n in CONFIGS if n in st] for s in names]
    tex.write_table(tabdir / f"tab_e1_stages{suffix}.tex", ["Span"] + [n for n in CONFIGS if n in st], rows,
                    "Mean per-stage span duration (ms) from request-log spans, upstream 50 ms, concurrency 1.",
                    "tab:e1-stages")
    return [f"tab_e1_overhead{suffix}.tex", f"tab_e1_stages{suffix}.tex"]


def summary_md(res: dict) -> str:
    cells = res["cells"]
    lines = ["| upstream ms | conc | config | p50 added | p95 added | p99 added |", "|---|---|---|---|---|---|"]
    for key, c in sorted(cells.items(), key=lambda kv: (kv[1]["upstream_ms"], kv[1]["concurrency"], kv[1]["config"])):
        if c["config"] == "direct":
            continue
        a = c["added_ms"]
        lines.append(f"| {c['upstream_ms']} | {c['concurrency']} | {c['config']} | "
                     + " | ".join(f"{a[q]['est']:.2f}" for q in ('p50', 'p95', 'p99')) + " |")
    return "\n".join(lines)
