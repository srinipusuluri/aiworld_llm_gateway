"""E9 routing strategies: weighted, canary, round robin, latency."""
from __future__ import annotations

import numpy as np
from scipy import stats as sps

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, run_load
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E9"
TITLE = "Routing strategies"
CAPTIONS = {
    "fig_e9_weighted": "Weighted routing: realized traffic share versus configured weight (error bars: Wilson 95% CI).",
    "fig_e9_canary": "Canary routing: observed canary share of users versus configured percentage (Wilson 95% CI); the diagonal is exact.",
    "fig_e9_latency": "Latency-aware routing: fraction of requests sent to the currently faster arm (rolling window of 20) before and after the two upstream latencies are swapped (dashed line).",
}
HDR = ("x-request-id", "x-gateway-model")


def _arms(res) -> list[str | None]:
    return [r.hdr.get("x-gateway-model") if r.status == 200 else None for r in res]


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg}
    with Upstream() as up:
        up.configure("primary", latency_ms=3)
        up.configure("secondary", latency_ms=3)
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e9") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            t = ad.tenant("e9", pii_mode="off", injection=False, output_redaction=False)
            key = next(iter(t["apps"].values()))["key"]
            url = gw.url + "/v1/chat/completions"
            hdr = key_headers(key)

            # ---- weighted
            w = cfg["weights"]
            for a in w:
                ad.model(a, "openai", f"{a}-id")
            ad.route("w-route", list(w), "weighted", weights=w)
            n = cfg["n_weighted"]
            res = aio(run_load(url, hdr, lambda i: chat_body("w-route", i), n, 8, keep_headers=HDR))
            arms = _arms(res)
            tot = sum(w.values())
            obs = np.array([arms.count(a) for a in w])
            exp = np.array([w[a] / tot for a in w]) * sum(obs)
            chi = sps.chisquare(obs, exp)
            reps = []
            per = max(10, n // cfg["chisq_reps"])
            for r in range(cfg["chisq_reps"]):
                sub = arms[r * per:(r + 1) * per]
                o = np.array([sub.count(a) for a in w])
                reps.append(float(sps.chisquare(o, np.array([w[a] / tot for a in w]) * o.sum()).pvalue))
            out["weighted"] = {"n": n, "targets": list(w), "weights": w, "observed": obs.tolist(), "expected": exp.tolist(),
                               "share": [stats.wilson(int(o), int(sum(obs))) for o in obs], "chisq": float(chi.statistic),
                               "p_value": float(chi.pvalue), "errors": n - int(sum(obs)),
                               "rep_p_values": reps, "rep_fraction_p_below_0.05": float(np.mean([p < 0.05 for p in reps])),
                               "rep_ks_uniformity_p": float(sps.kstest(reps, "uniform").pvalue) if len(reps) >= 5 else None}

            # ---- canary
            out["canary"] = []
            ad.model("c-stable", "openai", "c-stable-id")
            ad.model("c-canary", "openai", "c-canary-id")
            for pct in cfg["canary_pcts"]:
                ad.route(f"c-route-{pct}", ["c-stable", "c-canary"], "canary", canary_percent=float(pct))
                U, R = cfg["canary_users"], cfg["canary_reqs_per_user"]
                res = aio(run_load(url, hdr, lambda i: chat_body(f"c-route-{pct}", i, user=f"user-{i % U}"), U * R, 8, keep_headers=HDR))
                by_user: dict[int, set] = {}
                for r in res:
                    if r.status == 200:
                        by_user.setdefault(r.i % U, set()).add(r.hdr.get("x-gateway-model"))
                sticky = sum(1 for v in by_user.values() if len(v) == 1)
                canary_users = sum(1 for v in by_user.values() if v == {"c-canary"})
                req_canary = sum(1 for r in res if r.hdr.get("x-gateway-model") == "c-canary")
                out["canary"].append({"percent": pct, "users": len(by_user), "requests": len(res), "sticky_users": sticky,
                                      "stickiness": sticky / max(1, len(by_user)), "canary_user_share": stats.wilson(canary_users, len(by_user)),
                                      "canary_request_share": stats.wilson(req_canary, len(res)),
                                      "abs_share_error_pp": abs(canary_users / max(1, len(by_user)) * 100 - pct)})

            # ---- round robin (sequential and concurrent)
            for a in ("r-a", "r-b", "r-c"):
                ad.model(a, "openai", f"{a}-id")
            ad.route("rr-route", ["r-a", "r-b", "r-c"], "round_robin")
            out["round_robin"] = {}
            for name, conc in (("sequential", 1), ("concurrent8", 8)):
                res = aio(run_load(url, hdr, lambda i: chat_body("rr-route", i), cfg["n_rr"], conc, keep_headers=HDR))
                arms = _arms(res)
                cnt = [arms.count(a) for a in ("r-a", "r-b", "r-c")]
                out["round_robin"][name] = {"n": cfg["n_rr"], "counts": cnt, "max_minus_min": max(cnt) - min(cnt),
                                            "chisq_p": float(sps.chisquare(cnt).pvalue), "errors": cfg["n_rr"] - sum(cnt)}

            # ---- latency strategy convergence
            out["latency"] = []
            for rep in range(3):
                fa, sl = f"l-fast{rep}", f"l-slow{rep}"
                ad.model(fa, "openai", f"{fa}-id")
                ad.model(sl, "ollama", f"{sl}-id")
                ad.route(f"lat-route-{rep}", [fa, sl], "latency")
                up.configure("primary", latency_ms=20)
                up.configure("secondary", latency_ms=150)
                seq = []
                switch = cfg["latency_switch_at"]
                for i in range(cfg["latency_n"]):
                    if i == switch:
                        up.configure("primary", latency_ms=150)
                        up.configure("secondary", latency_ms=20)
                    r = aio(run_load(url, hdr, lambda j, i=i: chat_body(f"lat-route-{rep}", i * 10 + j), 1, 1, keep_headers=HDR))[0]
                    seq.append(r.hdr.get("x-gateway-model") if r.status == 200 else None)
                faster_idx = [(a == fa) if i < switch else (a == sl) for i, a in enumerate(seq)]
                pre = faster_idx[10:switch]
                post = faster_idx[switch:]
                conv = next((k for k in range(len(post) - 4) if all(post[k:k + 5])), None)
                out["latency"].append({"rep": rep, "n": len(seq), "switch_at": switch, "faster_arm_frac_pre": float(np.mean(pre)) if pre else None,
                                       "faster_arm_frac_post_tail": float(np.mean(post[len(post) // 2:])) if post else None,
                                       "requests_to_converge_after_switch": conv, "faster_arm_sequence": [bool(x) for x in faster_idx]})
            up.configure("primary", latency_ms=3)
            up.configure("secondary", latency_ms=3)
            ad.close()
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    w = res["weighted"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    cfgw = np.array([w["weights"][a] / sum(w["weights"].values()) for a in w["targets"]])
    y = np.array([s[0] for s in w["share"]])
    ax.errorbar(cfgw, y, yerr=style.errs(y, [s[1] for s in w["share"]], [s[2] for s in w["share"]]), fmt="o", color=PAL[2], capsize=2)
    ax.plot([0, 0.6], [0, 0.6], color="gray", lw=0.6)
    ax.set_xlabel("configured weight (normalized)")
    ax.set_ylabel("observed share")
    ax.text(0.02, 0.9, f"chi-square p = {w['p_value']:.2f}", transform=ax.transAxes, fontsize=7)
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e9_weighted", suffix)
    c = res["canary"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    x = np.array([k["percent"] for k in c], float)
    y = np.array([k["canary_user_share"][0] * 100 for k in c])
    ax.errorbar(x, y, yerr=style.errs(y, [k["canary_user_share"][1] * 100 for k in c], [k["canary_user_share"][2] * 100 for k in c]), fmt="s", color=PAL[1], capsize=2)
    ax.plot([0, max(x) * 1.1], [0, max(x) * 1.1], color="gray", lw=0.6)
    ax.set_xlabel("configured canary percentage")
    ax.set_ylabel("observed canary share of users (%)")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e9_canary", suffix)
    fig, ax = style.plt.subplots(figsize=DOUBLE)
    for j, l in enumerate(res["latency"]):
        s = np.array(l["faster_arm_sequence"], float)
        k = np.convolve(s, np.ones(20) / 20, mode="valid")
        ax.plot(np.arange(len(k)) + 19, k, color=PAL[j + 1], ls=LS[j], label=f"run {j + 1}")
    ax.axvline(res["params"]["latency_switch_at"], color="gray", ls="--")
    ax.set_xlabel("request index")
    ax.set_ylabel("fraction to faster arm (rolling 20)")
    ax.set_ylim(-0.02, 1.02)
    ax.legend()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e9_latency", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    w = res["weighted"]
    rows = [[a, w["weights"][a], w["observed"][i], w["expected"][i], tex.ci(*w["share"][i], nd=3)] for i, a in enumerate(w["targets"])]
    tex.write_table(tabdir / f"tab_e9_weighted{suffix}.tex", ["Target", "Weight", "Observed", "Expected", "Share (Wilson 95%)"], rows,
                    f"Weighted routing, N={w['n']}, chi-square p={w['p_value']:.3f}.", "tab:e9-weighted", colfmt="lrrrl")
    rows = [[k["percent"], k["users"], tex.ci(*k["canary_user_share"], nd=3), k["abs_share_error_pp"], k["stickiness"]] for k in res["canary"]]
    rows += [[f"RR {n}", v["n"], str(v["counts"]), v["max_minus_min"], v["chisq_p"]] for n, v in res["round_robin"].items()]
    tex.write_table(tabdir / f"tab_e9_canary_rr{suffix}.tex", ["Setting", "N", "Observed", "Error / max-min", "Stickiness / chi p"], rows,
                    "Canary (user share, stickiness) and round-robin evenness.", "tab:e9-canary", colfmt="lrlrr", size=r"\scriptsize")
    return [f"tab_e9_weighted{suffix}.tex", f"tab_e9_canary_rr{suffix}.tex"]


def summary_md(res: dict) -> str:
    w = res["weighted"]
    L = [f"weighted: observed {w['observed']} expected {[round(x, 1) for x in w['expected']]} chi2 p={w['p_value']:.3f}; repeated-batch p<0.05 fraction {w['rep_fraction_p_below_0.05']:.2f}"]
    for k in res["canary"]:
        L.append(f"canary {k['percent']}%: user share {k['canary_user_share'][0] * 100:.1f}% (err {k['abs_share_error_pp']:.1f} pp), stickiness {k['stickiness']:.3f}")
    for n, v in res["round_robin"].items():
        L.append(f"round robin {n}: counts {v['counts']} (max-min {v['max_minus_min']})")
    for l in res["latency"]:
        L.append(f"latency rep{l['rep']}: faster-arm fraction pre {l['faster_arm_frac_pre']:.2f}, post-tail {l['faster_arm_frac_post_tail']:.2f}, converge after {l['requests_to_converge_after_switch']} reqs")
    return "\n".join(L)
