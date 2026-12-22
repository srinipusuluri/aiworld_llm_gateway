"""Statistics helpers: bootstrap / t / Wilson intervals, percentiles."""
from __future__ import annotations

import math

import numpy as np
from scipy import stats as sps

RNG_SEED = 20261222


def rng(seed: int = RNG_SEED) -> np.random.Generator:
    return np.random.default_rng(seed)


def pct(x, q: float) -> float:
    x = np.asarray(x, dtype=float)
    return float(np.percentile(x, q)) if x.size else float("nan")


def summarize(x) -> dict:
    x = np.asarray(x, dtype=float)
    if x.size == 0:
        return {"n": 0}
    return {"n": int(x.size), "mean": float(x.mean()), "std": float(x.std(ddof=1)) if x.size > 1 else 0.0,
            "p50": pct(x, 50), "p90": pct(x, 90), "p95": pct(x, 95), "p99": pct(x, 99),
            "min": float(x.min()), "max": float(x.max())}


def t_ci(values, conf: float = 0.95) -> tuple[float, float, float]:
    """Mean and t-interval over (few) repetition-level values."""
    v = np.asarray([x for x in values if x is not None and not math.isnan(x)], dtype=float)
    if v.size == 0:
        return float("nan"), float("nan"), float("nan")
    m = float(v.mean())
    if v.size < 2:
        return m, m, m
    se = float(v.std(ddof=1) / math.sqrt(v.size))
    h = float(sps.t.ppf(0.5 + conf / 2, v.size - 1) * se)
    return m, m - h, m + h


def bootstrap_ci(x, stat=np.mean, n_boot: int = 1000, conf: float = 0.95, seed: int = RNG_SEED
                 ) -> tuple[float, float, float]:
    x = np.asarray(x, dtype=float)
    if x.size == 0:
        return float("nan"), float("nan"), float("nan")
    g = rng(seed)
    n = x.size
    n_boot = int(n_boot)
    idx = g.integers(0, n, size=(n_boot, n)) if n * n_boot <= 5_000_000 else None
    if idx is not None:
        vals = np.array([stat(x[i]) for i in idx])
    else:
        vals = np.array([stat(x[g.integers(0, n, n)]) for _ in range(n_boot)])
    a = (1 - conf) / 2
    return float(stat(x)), float(np.quantile(vals, a)), float(np.quantile(vals, 1 - a))


def wilson(k: int, n: int, conf: float = 0.95) -> tuple[float, float, float]:
    """Point estimate and Wilson score interval for a proportion."""
    if n == 0:
        return float("nan"), float("nan"), float("nan")
    z = sps.norm.ppf(0.5 + conf / 2)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return p, max(0.0, c - h), min(1.0, c + h)


def diff_quantile_ci(a, b, q: float, n_boot: int = 500, seed: int = RNG_SEED):
    """Bootstrap CI for quantile_q(a) - quantile_q(b) (independent samples)."""
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    if a.size == 0 or b.size == 0:
        return float("nan"), float("nan"), float("nan")
    g = rng(seed)
    vals = np.empty(n_boot)
    for i in range(n_boot):
        vals[i] = np.percentile(a[g.integers(0, a.size, a.size)], q) - \
            np.percentile(b[g.integers(0, b.size, b.size)], q)
    return (float(np.percentile(a, q) - np.percentile(b, q)),
            float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975)))


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else float("nan")
    r = tp / (tp + fn) if tp + fn else float("nan")
    f = 2 * p * r / (p + r) if (p == p and r == r and p + r > 0) else float("nan")
    return {"precision": p, "recall": r, "f1": f}


def bootstrap_prf(per_doc: np.ndarray, n_boot: int = 500, seed: int = RNG_SEED) -> dict:
    """per_doc: array (n_docs, 3) of tp, fp, fn. Doc-level bootstrap CIs for P/R/F1."""
    g = rng(seed)
    n = per_doc.shape[0]
    tot = per_doc.sum(axis=0)
    point = prf(int(tot[0]), int(tot[1]), int(tot[2]))
    res = {"precision": [], "recall": [], "f1": []}
    for _ in range(n_boot):
        s = per_doc[g.integers(0, n, n)].sum(axis=0)
        r = prf(int(s[0]), int(s[1]), int(s[2]))
        for k in res:
            res[k].append(r[k])
    out = {"tp": int(tot[0]), "fp": int(tot[1]), "fn": int(tot[2])}
    for k in res:
        arr = np.array(res[k], dtype=float)
        arr = arr[~np.isnan(arr)]
        out[k] = point[k]
        out[k + "_ci"] = [float(np.quantile(arr, 0.025)), float(np.quantile(arr, 0.975))] if arr.size else [None, None]
    return out
