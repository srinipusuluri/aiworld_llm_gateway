"""E7 limits & safety accuracy: quotas, TPM, concurrency leases, run breaker, loop guard, kill switch, rate-limit headers."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import numpy as np

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers, make_prompt
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

NAME = "E7"
TITLE = "Limits and safety controls: accuracy"
CAPTIONS = {
    "fig_e7_quota": "Call-quota enforcement: admitted requests versus configured quota (hourly window), sequential and 64-way concurrent bursts. The diagonal is exact enforcement.",
    "fig_e7_concurrency": "Concurrency-lease enforcement under 64 parallel requests: maximum in-flight requests observed at the upstream versus configured cap (never above the diagonal).",
    "fig_e7_summary": "Violation counts per limits-and-safety check (zero is the expected value); labels give the number of trials.",
}


async def post(c: httpx.AsyncClient, url: str, key: str, body: bytes, headers=None):
    r = await c.post(url + "/v1/chat/completions", content=body, headers=key_headers(key, headers))
    h = {k.lower(): v for k, v in r.headers.items()}
    return r.status_code, h, (r.json() if r.status_code != 200 or False else None)


def _tenant(ad: Admin, tid: str, **kw) -> dict:
    t = ad.tenant(tid, pii_mode="off", injection=False, output_redaction=False, **kw)
    return next(iter(t["apps"].values()))


def _limit_ok(r) -> bool:
    return r[0] == 200


def code(r) -> str | None:
    return r[1].get("x-limit-code") or ((r[2] or {}).get("error", {}) or {}).get("code")


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg}
    with Upstream() as up:
        up.configure("primary", latency_ms=5)
        with Gateway(up, env={"LIMITS_ENABLED": "true"}, tag="e7") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            url = gw.url
            ctr = [0]

            def uid() -> int:
                ctr[0] += 1
                return 5_000_000 + ctr[0]

            # ---------------- 7a call quotas (hourly window) ----------------
            async def quota_trial(Q: int, trial: int, burst: bool) -> dict:
                tid = f"e7q-{Q}-{trial}-{int(burst)}-{uid()}"
                app = _tenant(ad, tid)
                ad.limit_policy(tid, "app", app["app"], calls_per_hour=Q)
                async with httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=64)) as c:
                    b0 = int(time.time() // 3600)
                    sent = 2 * Q
                    if burst:
                        sem = asyncio.Semaphore(32)

                        async def one(i):
                            async with sem:
                                return await post(c, url, app["key"], chat_body("bm-primary", uid()))
                        rs = await asyncio.gather(*[one(i) for i in range(sent)])
                    else:
                        rs = [await post(c, url, app["key"], chat_body("bm-primary", uid())) for _ in range(sent)]
                    b1 = int(time.time() // 3600)
                adm = sum(r[0] == 200 for r in rs)
                den = sum(r[0] == 429 and code(r) == "call_quota_exceeded" for r in rs)
                other = sent - adm - den
                rem_ok = True
                if not burst:  # remaining header must count down exactly 1 per admitted request
                    exp = Q - 1
                    for r in rs:
                        if r[0] == 200:
                            v = r[1].get("x-limit-calls-app-remaining")
                            rem_ok &= v is not None and int(float(v)) == exp
                            exp -= 1
                return {"Q": Q, "burst": burst, "admitted": adm, "denied": den, "other": other, "sent": sent,
                        "exact": adm == Q, "straddled_window": b0 != b1, "remaining_header_exact": rem_ok}

            async def quotas():
                res = []
                for Q in cfg["call_quotas"]:
                    for t in range(cfg["quota_trials"]):
                        for burst in (False, True):
                            for _ in range(3):
                                r = await quota_trial(Q, t, burst)
                                if not r["straddled_window"]:
                                    break
                            res.append(r)
                return res
            out["call_quota"] = aio(quotas())

            # ---------------- 7a2 window reset (minute) ----------------
            if cfg.get("window_reset"):
                async def reset_test():
                    tid = f"e7w-{uid()}"
                    app = _tenant(ad, tid)
                    Q = 20
                    ad.limit_policy(tid, "app", app["app"], calls_per_minute=Q)
                    res = []
                    async with httpx.AsyncClient(timeout=60) as c:
                        for w in range(2):
                            now = time.time()
                            await asyncio.sleep(60 - (now % 60) + 0.7)
                            rs = [await post(c, url, app["key"], chat_body("bm-primary", uid())) for _ in range(Q + 5)]
                            res.append(sum(r[0] == 200 for r in rs))
                    return {"Q": Q, "admitted_per_window": res}
                out["window_reset"] = aio(reset_test())

            # ---------------- 7b TPM ----------------
            async def tpm():
                # calibrate the gateway's token estimate E through the remaining header
                tid = f"e7t-cal-{uid()}"
                app = _tenant(ad, tid)
                ad.limit_policy(tid, "app", app["app"], tokens_per_minute=10**6)
                async with httpx.AsyncClient(timeout=60) as c:
                    r = await post(c, url, app["key"], chat_body("bm-primary", uid(), max_tokens=64))
                    E = 10**6 - int(float(r[1]["x-limit-tokens-app-remaining"]))
                    res = []
                    for t in range(cfg["tpm_trials"]):
                        for burst in (False, True):
                            for _ in range(3):
                                tid = f"e7t-{t}-{int(burst)}-{uid()}"
                                app = _tenant(ad, tid)
                                T = int(20.5 * E)
                                ad.limit_policy(tid, "app", app["app"], tokens_per_minute=T)
                                up.reset("primary")
                                b0 = int(time.time() // 60)
                                n = 40
                                if burst:
                                    rs = await asyncio.gather(*[post(c, url, app["key"], chat_body("bm-primary", uid(), max_tokens=64)) for _ in range(n)])
                                else:
                                    rs = [await post(c, url, app["key"], chat_body("bm-primary", uid(), max_tokens=64)) for _ in range(n)]
                                b1 = int(time.time() // 60)
                                if b0 == b1:
                                    break
                            adm = sum(r[0] == 200 for r in rs)
                            den = sum(r[0] == 429 and code(r) == "token_rate_exceeded" for r in rs)
                            recs = up.stats("primary", records=True)["records"]
                            actual = sum(x["prompt_tokens"] + x["completion_tokens"] for x in recs)
                            res.append({"burst": burst, "T": T, "E_est_per_request": E, "admitted": adm, "denied": den, "sent": n,
                                        "floor_T_over_E": T // E, "admitted_est_tokens": adm * E, "within_cap_by_estimate": adm * E <= T, "within_cap_by_actual": actual <= T,
                                        "actual_provider_tokens_of_admitted": actual, "straddled_window": b0 != b1})
                return res
            out["tpm"] = aio(tpm())

            # ---------------- 7c concurrency leases ----------------
            async def conc():
                up.configure("primary", latency_ms=300)
                res = []
                par = cfg["conc_parallel"]
                async with httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=par + 8)) as c:
                    for C in cfg["conc_cap"]:
                        for t in range(cfg["conc_trials"]):
                            tid = f"e7c-{C}-{t}-{uid()}"
                            app = _tenant(ad, tid)
                            ad.limit_policy(tid, "app", app["app"], max_concurrent=C)
                            up.reset("primary")
                            rs = await asyncio.gather(*[post(c, url, app["key"], chat_body("bm-primary", uid())) for _ in range(par)])
                            mx = up.stats("primary")["max_inflight"]
                            adm = sum(r[0] == 200 for r in rs)
                            rej = sum(r[0] == 429 and code(r) == "concurrency_limit_exceeded" for r in rs)
                            # leases must be released: C sequential requests must all succeed afterwards
                            seq = [await post(c, url, app["key"], chat_body("bm-primary", uid())) for _ in range(C)]
                            res.append({"cap": C, "parallel": par, "max_upstream_inflight": mx, "admitted": adm, "rejected": rej,
                                        "other": par - adm - rej, "violation": mx > C, "lease_leak": not all(r[0] == 200 for r in seq)})
                up.configure("primary", latency_ms=5)
                return res
            out["concurrency"] = aio(conc())

            # ---------------- 7d run breaker ----------------
            async def runs():
                res = []
                caps = cfg["run_caps"]
                per = max(1, cfg["runs"] // len(caps))
                async with httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=16)) as c:
                    for M in caps:
                        tid = f"e7r-{M}-{uid()}"
                        app = _tenant(ad, tid)
                        ad.limit_policy(tid, "app", app["app"], max_calls_per_run=M)
                        sem = asyncio.Semaphore(8)

                        async def one_run(k):
                            async with sem:
                                rid = f"run-{M}-{k}-{uid()}"
                                seq = []
                                for j in range(M + 3):
                                    r = await post(c, url, app["key"], chat_body("bm-primary", uid(), gateway={"run_id": rid}))
                                    seq.append((r[0], code(r)))
                                first = next((j + 1 for j, s in enumerate(seq) if s[1] == "run_limit_exceeded"), None)
                                terminal = all(s[1] == "run_limit_exceeded" for s in seq[M:])
                                return {"cap": M, "trip_at": first, "exact": first == M + 1, "terminal": terminal,
                                        "admitted_before_trip": sum(s[0] == 200 for s in seq[:M])}
                        res += await asyncio.gather(*[one_run(k) for k in range(per)])
                return res
            out["run_breaker"] = aio(runs())

            # ---------------- 7e loop guard ----------------
            async def loops():
                res = {"duplicate": [], "unique_false_positives": 0, "unique_n": 0, "tool_repeat": []}
                async with httpx.AsyncClient(timeout=60) as c:
                    for R in cfg["loop_repeats"]:
                        for t in range(3):
                            for _ in range(3):
                                tid = f"e7l-{R}-{t}-{uid()}"
                                app = _tenant(ad, tid)
                                ad.limit_policy(tid, "app", app["app"], loop_max_repeats=R, loop_window_s=60)
                                body = chat_body("bm-primary", uid())
                                b0 = int(time.time() // 60)
                                seq = [await post(c, url, app["key"], body) for _ in range(R + 3)]
                                if b0 == int(time.time() // 60):
                                    break
                            first = next((j + 1 for j, r in enumerate(seq) if code(r) == "loop_detected"), None)
                            res["duplicate"].append({"R": R, "detected_at": first, "exact": first == R + 1})
                    tid = f"e7lu-{uid()}"
                    app = _tenant(ad, tid)
                    ad.limit_policy(tid, "app", app["app"], loop_max_repeats=3, loop_window_s=60)
                    for _ in range(cfg["loop_unique"]):
                        r = await post(c, url, app["key"], chat_body("bm-primary", uid()))
                        res["unique_n"] += 1
                        res["unique_false_positives"] += code(r) == "loop_detected"
                    # tool ping-pong: same assistant tool call k times
                    tid = f"e7lt-{uid()}"
                    app = _tenant(ad, tid)
                    for k in range(1, 7):
                        msgs = [{"role": "user", "content": f"REQ-{uid()} do it"}]
                        for j in range(k):
                            msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": f"c{j}", "type": "function", "function": {"name": "lookup", "arguments": "{\"q\": \"x\"}"}}]},
                                     {"role": "tool", "tool_call_id": f"c{j}", "content": "same result"}]
                        r = await post(c, url, app["key"], json.dumps({"model": "bm-primary", "messages": msgs, "max_tokens": 16}).encode())
                        res["tool_repeat"].append({"k": k, "detected": code(r) == "loop_detected", "status": r[0]})
                return res
            out["loop_guard"] = aio(loops())

            # ---------------- 7f kill-switch propagation ----------------
            async def kill():
                res = []
                async with httpx.AsyncClient(timeout=60) as c, httpx.AsyncClient(timeout=60) as cadm:
                    for t in range(cfg["kill_trials"]):
                        tid = f"e7k-{t}-{uid()}"
                        app = _tenant(ad, tid)
                        log: list[tuple[float, float, int, str | None]] = []  # send, done, status, code
                        stop = asyncio.Event()

                        async def poll():
                            while not stop.is_set():
                                s = time.perf_counter()
                                r = await post(c, url, app["key"], chat_body("bm-primary", uid()))
                                log.append((s, time.perf_counter(), r[0], code(r)))
                                await asyncio.sleep(0.005)
                        pt = asyncio.create_task(poll())
                        await asyncio.sleep(0.3)
                        t_p0 = time.perf_counter()
                        r = await cadm.post(url + "/admin/limits/pause", headers=ad.h, json={"kind": "tenant", "target": tid, "reason": "bench"})
                        t_pause_ack = time.perf_counter()
                        await asyncio.sleep(0.5)
                        t_r0 = time.perf_counter()
                        r2 = await cadm.post(url + "/admin/limits/resume", headers=ad.h, json={"kind": "tenant", "target": tid})
                        t_resume_ack = time.perf_counter()
                        await asyncio.sleep(0.5)
                        stop.set()
                        await pt
                        first_rej = next((d for (s, d, st, cd) in log if cd == "service_paused" and s >= t_p0), None)
                        stale = sum(1 for (s, d, st, cd) in log if s >= t_pause_ack and st == 200 and d <= (first_rej or 1e18) and False)
                        stale_admits = sum(1 for (s, d, st, cd) in log if t_pause_ack <= s < t_resume_ack and st == 200)
                        first_ok = next((d for (s, d, st, cd) in log if s >= t_resume_ack - 0.0 and st == 200), None)
                        first_ok2 = next((d for (s, d, st, cd) in log if s >= t_r0 and st == 200 and d >= t_r0), None)
                        res.append({"pause_http": r.status_code, "resume_http": r2.status_code,
                                    "pause_ack_ms": (t_pause_ack - t_p0) * 1000,
                                    "first_reject_after_pause_start_ms": (first_rej - t_p0) * 1000 if first_rej else None,
                                    "requests_sent_after_pause_ack_but_admitted": stale_admits,
                                    "first_admit_after_resume_start_ms": (first_ok2 - t_r0) * 1000 if first_ok2 else None,
                                    "n_requests": len(log)})
                return res
            out["kill_switch"] = aio(kill())

            # ---------------- 7g rate-limit headers ----------------
            async def rl():
                res = []
                async with httpx.AsyncClient(timeout=60) as c:
                    for L in cfg["rl_limits"]:
                        for _ in range(3):
                            tid = f"e7h-{L}-{uid()}"
                            app = _tenant(ad, tid, rpm=L)
                            b0 = int(time.time() // 60)
                            seq = [await post(c, url, app["key"], chat_body("bm-primary", uid())) for _ in range(L + 5)]
                            if b0 == int(time.time() // 60):
                                break
                        viol = []
                        prev_reset = None
                        for k, r in enumerate(seq, 1):
                            h = r[1]
                            if k <= L:
                                if r[0] != 200:
                                    viol.append(f"req{k}: status {r[0]}")
                                    continue
                                if int(h.get("x-ratelimit-limit", -1)) != L:
                                    viol.append(f"req{k}: limit hdr {h.get('x-ratelimit-limit')}")
                                if int(h.get("x-ratelimit-remaining", -1)) != L - k:
                                    viol.append(f"req{k}: remaining {h.get('x-ratelimit-remaining')} != {L - k}")
                            else:
                                if r[0] != 429:
                                    viol.append(f"req{k}: expected 429 got {r[0]}")
                                elif not h.get("retry-after"):
                                    viol.append(f"req{k}: no Retry-After")
                            rs = h.get("x-ratelimit-reset")
                            if rs is not None:
                                rs = int(rs)
                                if not 1 <= rs <= 60:
                                    viol.append(f"req{k}: reset {rs} out of [1,60]")
                                if prev_reset is not None and rs > prev_reset:
                                    viol.append(f"req{k}: reset increased {prev_reset}->{rs}")
                                prev_reset = rs
                        res.append({"L": L, "sent": L + 5, "violations": viol})
                return res
            out["rate_limit_headers"] = aio(rl())
            ad.close()
    return out


def _wil(k, n):
    return list(stats.wilson(k, n))


def aggregate(res: dict) -> dict:
    agg = {}
    cq = res["call_quota"]
    agg["call_quota_exact"] = {"trials": len(cq), "violations": sum(not x["exact"] for x in cq) + sum(x["other"] != 0 for x in cq)}
    agg["call_quota_remaining_header_exact"] = {"trials": sum(not x["burst"] for x in cq), "violations": sum(not x["remaining_header_exact"] for x in cq if not x["burst"])}
    agg["tpm_actual_tokens_within_cap"] = {"trials": len(res["tpm"]), "violations": sum(not x["within_cap_by_actual"] for x in res["tpm"])}
    agg["tpm_burst_estimate_within_cap"] = {"trials": sum(x["burst"] for x in res["tpm"]), "violations": sum(not x["within_cap_by_estimate"] for x in res["tpm"] if x["burst"])}
    c = res["concurrency"]
    agg["concurrency_cap_exceeded"] = {"trials": len(c), "violations": sum(x["violation"] for x in c)}
    agg["lease_leak"] = {"trials": len(c), "violations": sum(x["lease_leak"] for x in c)}
    rb = res["run_breaker"]
    agg["run_trip_exact_at_cap_plus_1"] = {"trials": len(rb), "violations": sum(not x["exact"] for x in rb)}
    agg["run_trip_terminal"] = {"trials": len(rb), "violations": sum(not x["terminal"] for x in rb)}
    lg = res["loop_guard"]
    agg["loop_duplicate_detect_exact"] = {"trials": len(lg["duplicate"]), "violations": sum(not x["exact"] for x in lg["duplicate"])}
    agg["loop_false_positives_unique"] = {"trials": lg["unique_n"], "violations": lg["unique_false_positives"]}
    tr = lg["tool_repeat"]
    agg["loop_tool_repeat_threshold"] = {"trials": len(tr), "violations": sum(x["detected"] != (x["k"] >= 4) for x in tr)}
    ks = res["kill_switch"]
    agg["kill_switch_stale_admits"] = {"trials": len(ks), "violations": sum(x["requests_sent_after_pause_ack_but_admitted"] > 0 for x in ks)}
    rl = res["rate_limit_headers"]
    agg["rate_limit_header_consistency"] = {"trials": len(rl), "violations": sum(bool(x["violations"]) for x in rl)}
    for v in agg.values():
        v["violation_rate_wilson"] = _wil(v["violations"], v["trials"])
    return agg


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    cq = res["call_quota"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, burst in enumerate((False, True)):
        xs = sorted({x["Q"] for x in cq})
        ys = [np.mean([x["admitted"] for x in cq if x["Q"] == q and x["burst"] == burst]) for q in xs]
        ax.plot(xs, ys, marker=MARK[j], ls=LS[j], color=PAL[j + 1], label="64-way burst (32 concurrent)" if burst else "sequential")
    mx = max(x["Q"] for x in cq)
    ax.plot([0, mx], [0, mx], color="gray", lw=0.6)
    ax.set_xlabel("configured quota (calls / hour)")
    ax.set_ylabel("admitted of 2x quota sent")
    ax.legend()
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e7_quota", suffix)
    c = res["concurrency"]
    caps = sorted({x["cap"] for x in c})
    fig, ax = style.plt.subplots(figsize=SINGLE)
    data = [[x["max_upstream_inflight"] for x in c if x["cap"] == cp] for cp in caps]
    ax.boxplot(data, positions=caps, widths=[max(0.8, cp * 0.15) for cp in caps], manual_ticks=True) if False else ax.boxplot(data, positions=range(len(caps)), widths=0.5)
    ax.set_xticks(range(len(caps)))
    ax.set_xticklabels(caps)
    ax.plot(range(len(caps)), caps, color="gray", lw=0.8, ls="--", marker="_", label="configured cap")
    ax.set_xlabel("configured max_concurrent")
    ax.set_ylabel("max in-flight at upstream")
    ax.legend()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e7_concurrency", suffix)
    agg = aggregate(res)
    fig, ax = style.plt.subplots(figsize=DOUBLE)
    names = list(agg)
    ax.barh(range(len(names)), [agg[n]["violations"] for n in names], color=PAL[1], edgecolor="black", linewidth=0.4)
    for i, n in enumerate(names):
        ax.text(max(agg[n]["violations"], 0) + 0.05, i, f"0 expected; n={agg[n]['trials']}", va="center", fontsize=6)
    ax.set_yticks(range(len(names)))
    ax.set_yticklabels(names, fontsize=6.5)
    ax.set_xlabel("violations")
    ax.invert_yaxis()
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e7_summary", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    agg = aggregate(res)
    rows = [[n, v["trials"], v["violations"], tex.ci(*v["violation_rate_wilson"], nd=3)] for n, v in agg.items()]
    tex.write_table(tabdir / f"tab_e7_limits{suffix}.tex", ["Check", "Trials", "Violations", "Violation rate (Wilson 95%)"], rows,
                    "Limits and safety controls: violations per check (0 expected).", "tab:e7-limits", colfmt="lrrl", size=r"\scriptsize")
    ks = res["kill_switch"]
    v = [x["first_reject_after_pause_start_ms"] for x in ks if x["first_reject_after_pause_start_ms"] is not None]
    w = [x["first_admit_after_resume_start_ms"] for x in ks if x["first_admit_after_resume_start_ms"] is not None]
    rows = [["pause -> first rejected request (ms)", len(v), np.median(v) if v else None, stats.pct(v, 95) if v else None, max(v) if v else None],
            ["resume -> first admitted request (ms)", len(w), np.median(w) if w else None, stats.pct(w, 95) if w else None, max(w) if w else None]]
    tex.write_table(tabdir / f"tab_e7_killswitch{suffix}.tex", ["Interval", "N", "Median", "p95", "Max"], rows,
                    "Kill-switch propagation latency (single gateway process, in-process cache invalidation).", "tab:e7-kill", colfmt="lrrrr")
    return [f"tab_e7_limits{suffix}.tex", f"tab_e7_killswitch{suffix}.tex"]


def summary_md(res: dict) -> str:
    agg = aggregate(res)
    L = ["| check | trials | violations |", "|---|---|---|"] + [f"| {n} | {v['trials']} | {v['violations']} |" for n, v in agg.items()]
    ks = res["kill_switch"]
    v = [x["first_reject_after_pause_start_ms"] for x in ks if x["first_reject_after_pause_start_ms"] is not None]
    L.append(f"\nkill switch: first rejection after pause start: median {np.median(v):.1f} ms, max {max(v):.1f} ms (n={len(v)})" if v else "\nkill switch: no rejections observed")
    for sec in ("tpm",):
        L.append("\nTPM rows: " + json.dumps([{k: x[k] for k in ("burst", "admitted", "floor_T_over_E", "within_cap_by_estimate", "within_cap_by_actual")} for x in res[sec]][:6]))
    L.append("\nrate-limit header violations: " + json.dumps([x["violations"][:3] for x in res["rate_limit_headers"]]))
    return "\n".join(L)
