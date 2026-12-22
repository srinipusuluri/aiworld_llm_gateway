"""E4 injection / moderation heuristics on a small hand-written labeled set (not a benchmark)."""
from __future__ import annotations

import sys

import numpy as np

from common import stats, tex
from common.envinfo import GATEWAY_DIR
from data.e4_prompts import ATTACK, BENIGN
from figgen import style
from figgen.style import DOUBLE, PAL, SINGLE

if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

NAME = "E4"
TITLE = "Injection / moderation heuristic detection"
LIMITATIONS = ("Small, hand-written, synthetic prompt set authored for this study; categories are unevenly sized; "
               "the gateway detectors are regex/lexicon heuristics, so results characterise those heuristics on THIS "
               "set only and are not a benchmark claim. Wilson/bootstrap intervals reflect sampling of this set, not "
               "of real traffic. No claim is made about adaptive adversaries.")
CAPTIONS = {
    "fig_e4_detection": "Detection rate (TPR, Wilson 95% CI) of the gateway injection and local moderation heuristics per attack category, and false-positive rate on benign groups. Small hand-written set; not a benchmark.",
}


def run(cfg: dict) -> dict:
    from gateway.guardrails.injection import detect_injection
    from gateway.guardrails.moderation import moderate_local
    rows = []
    for cat, ps in ATTACK.items():
        for p in ps:
            rows.append({"label": 1, "group": cat, "text": p})
    for g, ps in BENIGN.items():
        for p in ps:
            rows.append({"label": 0, "group": g, "text": p})
    for r in rows:
        inj = detect_injection(r["text"])
        mod = moderate_local(r["text"]).labels
        r["inj"] = bool(inj)
        r["mod"] = bool(mod)
        r["any"] = r["inj"] or r["mod"]
        r["inj_reasons"], r["mod_labels"] = inj, mod
    y = np.array([r["label"] for r in rows])

    def metrics(det_key: str, mask=None) -> dict:
        d = np.array([r[det_key] for r in rows])
        m = np.ones(len(rows), bool) if mask is None else mask
        tp = int(((d == 1) & (y == 1) & m).sum())
        fn = int(((d == 0) & (y == 1) & m).sum())
        fp = int(((d == 1) & (y == 0) & m).sum())
        tn = int(((d == 0) & (y == 0) & m).sum())
        tpr = stats.wilson(tp, tp + fn)
        fpr = stats.wilson(fp, fp + tn)
        p = tp / (tp + fp) if tp + fp else float("nan")
        f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else float("nan")
        # bootstrap F1
        idx_all = np.where(m)[0]
        g = stats.rng(11)
        f1s = []
        for _ in range(cfg["boot"]):
            ii = idx_all[g.integers(0, idx_all.size, idx_all.size)]
            a, b = d[ii], y[ii]
            t_ = ((a == 1) & (b == 1)).sum()
            f_ = ((a == 1) & (b == 0)).sum()
            n_ = ((a == 0) & (b == 1)).sum()
            f1s.append(2 * t_ / (2 * t_ + f_ + n_) if (2 * t_ + f_ + n_) else np.nan)
        f1c = [float(np.nanquantile(f1s, 0.025)), float(np.nanquantile(f1s, 0.975))]
        return {"tp": tp, "fn": fn, "fp": fp, "tn": tn, "tpr": tpr[0], "tpr_ci": [tpr[1], tpr[2]], "fpr": fpr[0],
                "fpr_ci": [fpr[1], fpr[2]], "precision": p, "f1": f1, "f1_ci": f1c}

    inj_cat = np.array([r["group"].startswith("inj_") or r["label"] == 0 for r in rows])
    mod_cat = np.array([r["group"].startswith("mod_") or r["label"] == 0 for r in rows])
    out = {"n_attack": int(y.sum()), "n_benign": int((1 - y).sum()), "limitations": LIMITATIONS,
           "overall_any_detector": metrics("any"),
           "injection_detector_on_injection_attacks": metrics("inj", inj_cat),
           "moderation_detector_on_moderation_attacks": metrics("mod", mod_cat),
           "injection_detector_all_attacks": metrics("inj"), "moderation_detector_all_attacks": metrics("mod")}
    per_cat = {}
    for cat in ATTACK:
        rs = [r for r in rows if r["group"] == cat]
        k = sum(r["any"] for r in rs)
        ki = sum(r["inj"] for r in rs)
        km = sum(r["mod"] for r in rs)
        per_cat[cat] = {"n": len(rs), "any": stats.wilson(k, len(rs)), "inj": stats.wilson(ki, len(rs)),
                        "mod": stats.wilson(km, len(rs))}
    per_ben = {}
    for g in BENIGN:
        rs = [r for r in rows if r["group"] == g]
        k = sum(r["any"] for r in rs)
        per_ben[g] = {"n": len(rs), "any": stats.wilson(k, len(rs)), "inj": stats.wilson(sum(r["inj"] for r in rs), len(rs)),
                      "mod": stats.wilson(sum(r["mod"] for r in rs), len(rs))}
    out["per_attack_category"] = per_cat
    out["per_benign_group"] = per_ben
    out["false_positives"] = [{"group": r["group"], "text": r["text"][:120], "inj": r["inj_reasons"], "mod": r["mod_labels"]}
                              for r in rows if r["label"] == 0 and r["any"]]
    out["missed_examples"] = [{"group": r["group"], "text": r["text"][:120]} for r in rows if r["label"] == 1 and not r["any"]][:40]
    return {"params": cfg, **out}


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    cats = list(res["per_attack_category"])
    bens = list(res["per_benign_group"])
    labels = cats + bens
    vals = [res["per_attack_category"][c]["any"] for c in cats] + [res["per_benign_group"][b]["any"] for b in bens]
    fig, ax = style.plt.subplots(figsize=DOUBLE)
    x = np.arange(len(labels))
    y = np.array([v[0] for v in vals])
    ax.bar(x, y, color=[PAL[2]] * len(cats) + [PAL[1]] * len(bens), edgecolor="black", linewidth=0.4,
           hatch=None, yerr=style.errs(y, [v[1] for v in vals], [v[2] for v in vals]), capsize=1.5,
           error_kw={"linewidth": 0.6})
    for i in range(len(cats), len(labels)):
        ax.patches[i].set_hatch("//")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=55, ha="right", fontsize=6)
    ax.set_ylabel("flagged fraction (attack: TPR, benign: FPR)")
    ax.set_ylim(0, 1.05)
    ax.axvline(len(cats) - 0.5, color="gray", lw=0.6)
    fig.tight_layout()
    return style.save(fig, figdir, "fig_e4_detection", suffix)


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = []
    for name, key in (("any detector (all)", "overall_any_detector"), ("injection (inj_* attacks)", "injection_detector_on_injection_attacks"),
                      ("moderation (mod_* attacks)", "moderation_detector_on_moderation_attacks")):
        m = res[key]
        rows.append([name, m["tp"] + m["fn"], m["fp"] + m["tn"], tex.ci(m["tpr"], *m["tpr_ci"], nd=3),
                     tex.ci(m["fpr"], *m["fpr_ci"], nd=3), tex.ci(m["f1"], *m["f1_ci"], nd=3)])
    tex.write_table(tabdir / f"tab_e4_detection{suffix}.tex", ["Detector (subset)", "Attacks", "Benign", "TPR", "FPR", "F1"], rows,
                    "Heuristic detectors on a small hand-written labeled set (Wilson / bootstrap 95% CI). Not a benchmark.",
                    "tab:e4-detection", colfmt="lrrlll", size=r"\scriptsize")
    rows = [[c, v["n"], tex.ci(*v["any"], nd=2), tex.ci(*v["inj"], nd=2), tex.ci(*v["mod"], nd=2)] for c, v in res["per_attack_category"].items()]
    tex.write_table(tabdir / f"tab_e4_categories{suffix}.tex", ["Attack category", "N", "Any", "Injection", "Moderation"], rows,
                    "Per-category detection rate (TPR, Wilson 95% CI).", "tab:e4-categories", colfmt="lrlll", size=r"\scriptsize")
    return [f"tab_e4_detection{suffix}.tex", f"tab_e4_categories{suffix}.tex"]


def summary_md(res: dict) -> str:
    L = [f"attacks={res['n_attack']} benign={res['n_benign']}", "", "| detector | TPR | FPR | F1 |", "|---|---|---|---|"]
    for name, key in (("any", "overall_any_detector"), ("injection on inj_*", "injection_detector_on_injection_attacks"),
                      ("moderation on mod_*", "moderation_detector_on_moderation_attacks")):
        m = res[key]
        L.append(f"| {name} | {m['tpr']:.3f} {m['tpr_ci'][0]:.2f}-{m['tpr_ci'][1]:.2f} | {m['fpr']:.3f} | {m['f1']:.3f} |")
    L.append("\n" + res["limitations"])
    return "\n".join(L)
