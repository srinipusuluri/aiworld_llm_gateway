"""E3 PII detection quality on a synthetic labeled corpus + streaming-leak experiment."""
from __future__ import annotations

import sys
import time
from collections import defaultdict

import numpy as np

from common import stats, tex
from common.client import Admin, aio, key_headers, stream_once
from common.envinfo import GATEWAY_DIR
from common.procs import Gateway, Upstream
from common.synth_pii import NEG_KINDS, TYPES, make_negative, make_positive, stream_doc
from figgen import style
from figgen.style import DOUBLE, LS, MARK, PAL, SINGLE

if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

NAME = "E3"
TITLE = "PII detection quality and streaming leak"
CAPTIONS = {
    "fig_e3_pii_prf": "Per-type precision, recall and F1 of the gateway PII detector on the synthetic labeled corpus (document-level bootstrap 95% CI). Hard negatives (order numbers, versions, dates, hex ids, Luhn-invalid digit runs, ...) are included in the precision computation.",
    "fig_e3_stream_leak": "Streaming leak rate versus chunk size when a PII value is split across chunk boundaries at every offset: naive per-chunk redaction versus the gateway hold-buffer (_StreamText). Eligible samples are those whose value the whole-text detector finds. Wilson 95% CI.",
    "fig_e3_stream_latency": "Fraction of a response emitted before the final flush for the hold-buffer, versus total output length (the 128-character hold delays first output on short responses).",
}


def _overlap(a0, a1, b0, b1):
    return a0 < b1 and b0 < a1


def evaluate_corpus(docs: list[dict], boot: int) -> dict:
    from gateway.guardrails import find_pii_spans
    n = len(docs)
    per = {t: np.zeros((n, 3), dtype=np.int64) for t in TYPES}  # tp, fp, fn per doc
    exact = {t: [0, 0] for t in TYPES}
    sub: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    neg_hits: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    confusions: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for di, d in enumerate(docs):
        spans = find_pii_spans(d["text"])
        gold = d["gold"]
        for t in TYPES:
            g_t = [(s, e) for (tt, s, e) in gold if tt == t]
            p_t = [(s, e) for (s, e, tt) in spans if tt == t]
            tp = fn = 0
            for (gs, ge) in g_t:
                hit = [p for p in p_t if _overlap(p[0], p[1], gs, ge)]
                if hit:
                    tp += 1
                    exact[t][1] += 1
                    exact[t][0] += any(p == (gs, ge) for p in hit)
                else:
                    fn += 1
                    for (ps, pe, ptype) in spans:
                        if _overlap(ps, pe, gs, ge):
                            confusions[t][ptype] += 1
            fp = sum(1 for (ps, pe) in p_t if not any(_overlap(ps, pe, gs, ge) for gs, ge in g_t))
            per[t][di] = (tp, fp, fn)
        for (tt, s, e) in gold:
            ok = any(ptype == tt and _overlap(ps, pe, s, e) for (ps, pe, ptype) in spans)
            sub[(tt, d["subtype"])][0] += ok
            sub[(tt, d["subtype"])][1] += 1
        if d["kind"].startswith("neg:"):
            k = d["kind"][4:]
            neg_hits[k][1] += 1
            neg_hits[k][0] += bool(spans)
    types_out = {}
    for t in TYPES:
        o = stats.bootstrap_prf(per[t], n_boot=boot)
        o["exact_span_rate"] = exact[t][0] / exact[t][1] if exact[t][1] else None
        o["support"] = int(sum(1 for d in docs for g in d["gold"] if g[0] == t))
        types_out[t] = o
    tot = sum(per[t] for t in TYPES)
    micro = stats.bootstrap_prf(tot, n_boot=boot)
    macro = {k: float(np.mean([types_out[t][k] for t in TYPES])) for k in ("precision", "recall", "f1")}
    subtype = {f"{t}/{s}": {"recall": v[0] / v[1], "n": v[1], "ci95": list(stats.wilson(v[0], v[1])[1:])} for (t, s), v in sorted(sub.items())}
    negs = {k: {"false_positive_rate": v[0] / v[1], "n": v[1], "ci95": list(stats.wilson(v[0], v[1])[1:])} for k, v in neg_hits.items()}
    n_neg = sum(v[1] for v in neg_hits.values())
    n_negfp = sum(v[0] for v in neg_hits.values())
    return {"per_type": types_out, "micro": micro, "macro": macro, "subtype_recall": subtype,
            "negatives": negs, "negative_docs": n_neg, "negative_docs_with_any_detection": n_negfp,
            "negative_doc_fpr": list(stats.wilson(n_negfp, n_neg)),
            "confusions": {t: dict(v) for t, v in confusions.items()}}


# ------------------------------------------------------------------ streaming
def chunk_at(text: str, k: int, phase: int) -> list[str]:
    """Chunk boundaries at phase + j*k (so a boundary falls at `phase` inside the value)."""
    cuts = sorted({c for c in range(phase % k, len(text), k) if 0 < c < len(text)})
    out, prev = [], 0
    for c in cuts:
        out.append(text[prev:c])
        prev = c
    out.append(text[prev:])
    return [c for c in out if c]


def naive_stream(chunks: list[str]) -> str:
    from gateway.guardrails import redact_text
    return "".join(redact_text(c).text for c in chunks)


def gateway_stream(chunks: list[str]) -> tuple[str, int, list[float]]:
    from gateway.contracts.policy import GuardrailPolicy
    from gateway.core.pipeline import _StreamText
    proc = _StreamText(GuardrailPolicy(tenant_id="bench"), True, {}, {})
    out, first_at, fed, per_feed = [], -1, 0, []
    for c in chunks:
        t0 = time.perf_counter()
        red, _ = proc.feed(c)
        per_feed.append((time.perf_counter() - t0) * 1e6)
        fed += len(c)
        if red and first_at < 0:
            first_at = fed
        out.append(red)
    out.append(proc.flush()[0])
    return "".join(out), first_at, per_feed


def partial_leak(value: str, out: str) -> bool:
    L = max(4, (len(value) + 1) // 2)
    return any(value[i:i + L] in out for i in range(0, len(value) - L + 1))


def stream_experiment(cfg: dict) -> dict:
    from gateway.guardrails import find_pii_spans
    res = {"naive": defaultdict(lambda: [0, 0, 0]), "gateway": defaultdict(lambda: [0, 0, 0])}  # (k,type) -> leak, pleak, n
    elig = defaultdict(int)
    feed_us: list[float] = []
    naive_us: list[float] = []
    for t in TYPES:
        for i in range(cfg["stream_samples_per_type"]):
            d = stream_doc(t, i)
            g = d["gold"][0]
            if not any(tt == t and _overlap(s, e, g[1], g[2]) for (s, e, tt) in find_pii_spans(d["text"])):
                continue  # whole-text detector misses it: that is a detection miss (above), not a streaming leak
            v = d["value"]
            elig[t] += 1
            for k in cfg["chunk_sizes"]:
                lo, hi = g[1] + 1, g[2] - 1
                phases = sorted({p % k for p in range(lo, hi + 1)})  # every boundary offset inside the value
                for ph in phases:
                    chunks = chunk_at(d["text"], k, ph)
                    t0 = time.perf_counter()
                    n_out = naive_stream(chunks)
                    naive_us.append((time.perf_counter() - t0) * 1e6 / len(chunks))
                    g_out, _first, pf = gateway_stream(chunks)
                    if k == 4:
                        feed_us.extend(pf)
                    for nm, o in (("naive", n_out), ("gateway", g_out)):
                        r = res[nm][(k, t)]
                        r[0] += v in o
                        r[1] += partial_leak(v, o)
                        r[2] += 1
    out = {"eligible_docs": dict(elig), "by_chunk": {}, "by_type": {}}
    for nm in ("naive", "gateway"):
        out["by_chunk"][nm] = {}
        for k in cfg["chunk_sizes"]:
            leak = sum(res[nm][(k, t)][0] for t in TYPES)
            pl = sum(res[nm][(k, t)][1] for t in TYPES)
            n = sum(res[nm][(k, t)][2] for t in TYPES)
            out["by_chunk"][nm][str(k)] = {"full_leak": stats.wilson(leak, n), "partial_leak": stats.wilson(pl, n), "trials": n,
                                           "leaks": leak}
        out["by_type"][nm] = {t: {"full_leak_rate": (sum(res[nm][(k, t)][0] for k in cfg["chunk_sizes"]) /
                                                      max(1, sum(res[nm][(k, t)][2] for k in cfg["chunk_sizes"])))} for t in TYPES}
    out["per_feed_us_gateway_k4"] = stats.summarize(feed_us)
    out["per_chunk_us_naive"] = stats.summarize(naive_us)
    # buffering latency: share of output emitted before the final flush, vs response length
    lat = {}
    for L in (32, 64, 128, 192, 256, 512, 1024, 2048):
        txt = ("lorem ipsum dolor sit amet " * 100)[:L]
        chunks = [txt[i:i + 4] for i in range(0, L, 4)]
        from gateway.contracts.policy import GuardrailPolicy
        from gateway.core.pipeline import _StreamText
        proc = _StreamText(GuardrailPolicy(tenant_id="bench"), True, {}, {})
        emitted_before_flush = 0
        first = -1
        fed = 0
        for c in chunks:
            red, _ = proc.feed(c)
            fed += len(c)
            if red and first < 0:
                first = fed
            emitted_before_flush += len(red)
        lat[str(L)] = {"emitted_before_flush_frac": emitted_before_flush / L, "first_emit_after_chars": first}
    out["buffering"] = lat
    return out


def e2e_stream_leak(cfg: dict) -> dict:
    """Same leak question through the real gateway + fake streaming upstream."""
    out = {"gateway": {}, "direct_upstream": {}}
    with Upstream() as up:
        with Gateway(up, env={"LIMITS_ENABLED": "false"}, tag="e3") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            t = ad.tenant("e3", pii_mode="redact", output_redaction=True)
            key = next(iter(t["apps"].values()))["key"]
            import httpx

            async def go():
                async with httpx.AsyncClient(timeout=60) as c:
                    for k in cfg["e2e_chunks"]:
                        leaks = n = dleaks = 0
                        for j in range(cfg["e2e_n"]):
                            typ = TYPES[j % len(TYPES)]
                            d = stream_doc(typ, 10_000 + j)
                            g = d["gold"][0]
                            from gateway.guardrails import find_pii_spans
                            if not any(tt == typ and _overlap(s, e, g[1], g[2]) for (s, e, tt) in find_pii_spans(d["text"])):
                                continue
                            up.configure("primary", content=d["text"], stream_chunk_chars=k, latency_ms=1)
                            body = ('{"model":"bm-primary","stream":true,"messages":[{"role":"user","content":"hello"}]}').encode()
                            r = await stream_once(c, gw.url + "/v1/chat/completions", key_headers(key), body)
                            rd = await stream_once(c, up.base("primary") + "/chat/completions",
                                                   {"Authorization": "Bearer x", "Content-Type": "application/json"}, body)
                            n += 1
                            leaks += d["value"] in r["text"]
                            dleaks += d["value"] in rd["text"]
                        out["gateway"][str(k)] = {"leaks": leaks, "n": n, "rate_ci": list(stats.wilson(leaks, n))}
                        out["direct_upstream"][str(k)] = {"leaks": dleaks, "n": n}
            aio(go())
            ad.close()
    return out


def run(cfg: dict) -> dict:
    docs = []
    for t in TYPES:
        docs += [make_positive(t, i) for i in range(cfg["per_type_pos"])]
    for k in NEG_KINDS:
        docs += [make_negative(k, i) for i in range(cfg["negatives_per_kind"])]
    detection = evaluate_corpus(docs, cfg["boot"])
    stream = stream_experiment(cfg)
    e2e = e2e_stream_leak(cfg)
    return {"params": cfg, "corpus": {"docs": len(docs), "positives_per_type": cfg["per_type_pos"],
                                      "negatives": len([d for d in docs if d["kind"].startswith("neg:")]),
                                      "negative_kinds": NEG_KINDS,
                                      "note": "fully synthetic; seeds fixed in common/synth_pii.py"},
            "detection": detection, "streaming": stream, "streaming_e2e": e2e}


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    d = res["detection"]["per_type"]
    fig, ax = style.plt.subplots(figsize=DOUBLE)
    w = 0.27
    x = np.arange(len(TYPES))
    for j, m in enumerate(("precision", "recall", "f1")):
        y = np.array([d[t][m] for t in TYPES])
        lo, hi = style.errs(y, [d[t][m + "_ci"][0] for t in TYPES], [d[t][m + "_ci"][1] for t in TYPES])
        ax.bar(x + (j - 1) * w, y, w, yerr=[lo, hi], color=PAL[j + 1], hatch=style.HATCH[j], edgecolor="black",
               linewidth=0.4, capsize=1.5, error_kw={"linewidth": 0.6}, label=m)
    ax.set_xticks(x)
    ax.set_xticklabels([t.replace("_", "\n") for t in TYPES], fontsize=6.5)
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("score")
    ax.legend(ncol=3, loc="lower left")
    fig.tight_layout()
    out = style.save(fig, figdir, "fig_e3_pii_prf", suffix)
    st = res["streaming"]
    ks = res["params"]["chunk_sizes"]
    fig, ax = style.plt.subplots(figsize=SINGLE)
    for j, (nm, lab) in enumerate((("naive", "naive per-chunk redaction"), ("gateway", "gateway hold-buffer"))):
        y = np.array([st["by_chunk"][nm][str(k)]["full_leak"][0] for k in ks])
        lo = np.array([st["by_chunk"][nm][str(k)]["full_leak"][1] for k in ks])
        hi = np.array([st["by_chunk"][nm][str(k)]["full_leak"][2] for k in ks])
        ax.errorbar(ks, y, yerr=style.errs(y, lo, hi), marker=MARK[j], ls=LS[j], color=PAL[j + 1], capsize=2, label=lab)
    ax.set_xscale("log", base=2)
    ax.set_xlabel("stream chunk size (characters)")
    ax.set_ylabel("full-value leak rate")
    ax.set_ylim(-0.02, 1.02)
    ax.legend(loc="center right")
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e3_stream_leak", suffix)
    b = st["buffering"]
    Ls = sorted(int(x) for x in b)
    fig, ax = style.plt.subplots(figsize=SINGLE)
    ax.plot(Ls, [b[str(L)]["emitted_before_flush_frac"] for L in Ls], marker="o", color=PAL[2])
    ax.set_xscale("log", base=2)
    ax.set_xlabel("total response length (characters)")
    ax.set_ylabel("fraction emitted before final flush")
    ax.set_ylim(-0.02, 1.02)
    fig.tight_layout()
    out += style.save(fig, figdir, "fig_e3_stream_latency", suffix)
    return out


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    d = res["detection"]["per_type"]
    rows = [[t, d[t]["support"], tex.ci(d[t]["precision"], *d[t]["precision_ci"], nd=3), tex.ci(d[t]["recall"], *d[t]["recall_ci"], nd=3),
             tex.ci(d[t]["f1"], *d[t]["f1_ci"], nd=3)] for t in TYPES]
    m = res["detection"]["micro"]
    rows.append(["micro", sum(d[t]["support"] for t in TYPES), tex.ci(m["precision"], *m["precision_ci"], nd=3),
                 tex.ci(m["recall"], *m["recall_ci"], nd=3), tex.ci(m["f1"], *m["f1_ci"], nd=3)])
    tex.write_table(tabdir / f"tab_e3_pii{suffix}.tex", ["Type", "Support", "Precision", "Recall", "F1"], rows,
                    "PII detection on the synthetic corpus (document-level bootstrap 95% CI).", "tab:e3-pii",
                    colfmt="lrlll", size=r"\scriptsize")
    st = res["streaming"]["by_chunk"]
    rows = [[k, st["naive"][k]["trials"], tex.ci(*st["naive"][k]["full_leak"], nd=3), tex.ci(*st["gateway"][k]["full_leak"], nd=3),
             tex.ci(*st["naive"][k]["partial_leak"], nd=3), tex.ci(*st["gateway"][k]["partial_leak"], nd=3)] for k in st["naive"]]
    tex.write_table(tabdir / f"tab_e3_stream{suffix}.tex",
                    ["Chunk", "Trials", "Naive full leak", "Gateway full leak", "Naive partial", "Gateway partial"], rows,
                    "Streaming leak rate vs chunk size (Wilson 95% CI).", "tab:e3-stream", colfmt="rrllll", size=r"\scriptsize")
    return [f"tab_e3_pii{suffix}.tex", f"tab_e3_stream{suffix}.tex"]


def summary_md(res: dict) -> str:
    d = res["detection"]
    L = ["| type | support | precision | recall | F1 |", "|---|---|---|---|---|"]
    for t in TYPES:
        o = d["per_type"][t]
        L.append(f"| {t} | {o['support']} | {o['precision']:.3f} | {o['recall']:.3f} | {o['f1']:.3f} |")
    L.append(f"\nNegative docs with any detection: {d['negative_docs_with_any_detection']}/{d['negative_docs']}")
    L.append("\nStreaming full-leak rate by chunk size (naive / gateway): " + ", ".join(
        f"{k}: {v['full_leak'][0]:.3f}/{res['streaming']['by_chunk']['gateway'][k]['full_leak'][0]:.3f}"
        for k, v in res["streaming"]["by_chunk"]["naive"].items()))
    L.append(f"\nE2E leaks through gateway: {res['streaming_e2e']['gateway']}")
    return "\n".join(L)
