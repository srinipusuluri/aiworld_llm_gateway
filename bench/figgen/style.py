"""Shared matplotlib style: vector PDF + 300-dpi PNG, Okabe-Ito colorblind-safe palette,
distinct markers/linestyles so figures remain readable in grayscale."""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Okabe & Ito (2008) palette, ordered for luminance spread
PAL = ["#000000", "#D55E00", "#0072B2", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442"]
MARK = ["o", "s", "^", "D", "v", "P", "X", "*"]
LS = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1)), "-", "--"]
HATCH = ["", "//", "..", "xx", "\\\\", "++", "--", "oo"]

SINGLE = (3.45, 2.55)
DOUBLE = (7.1, 2.9)


def apply() -> None:
    plt.rcParams.update({
        "font.family": "serif", "font.serif": ["DejaVu Serif", "Times New Roman", "Times"],
        "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8.5, "legend.fontsize": 7,
        "xtick.labelsize": 7, "ytick.labelsize": 7, "axes.linewidth": 0.6, "lines.linewidth": 1.2,
        "lines.markersize": 4, "axes.grid": True, "grid.alpha": 0.3, "grid.linewidth": 0.4,
        "savefig.dpi": 300, "figure.dpi": 120, "pdf.fonttype": 42, "ps.fonttype": 42,
        "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
        "axes.prop_cycle": matplotlib.cycler(color=PAL),
    })


def save(fig, figdir: Path, name: str, suffix: str = "") -> list[str]:
    figdir.mkdir(parents=True, exist_ok=True)
    out = []
    for ext in ("pdf", "png"):
        p = figdir / f"{name}{suffix}.{ext}"
        fig.savefig(p, bbox_inches="tight", dpi=300)
        out.append(p.name)
    plt.close(fig)
    return out


apply()


def errs(y, lo, hi):
    import numpy as np
    y, lo, hi = np.asarray(y, float), np.asarray(lo, float), np.asarray(hi, float)
    return [np.maximum(y - lo, 0), np.maximum(hi - y, 0)]
