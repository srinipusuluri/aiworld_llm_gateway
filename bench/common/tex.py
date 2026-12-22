"""LaTeX (booktabs) table writer."""
from __future__ import annotations

from pathlib import Path


def esc(s) -> str:
    s = str(s)
    for a, b in (("\\", r"\textbackslash{}"), ("&", r"\&"), ("%", r"\%"), ("_", r"\_"), ("#", r"\#"),
                 ("$", r"\$"), ("{", r"\{"), ("}", r"\}"), ("~", r"\textasciitilde{}"), ("^", r"\^{}")):
        s = s.replace(a, b)
    return s


def fmt(v, nd: int = 2) -> str:
    if v is None:
        return "--"
    if isinstance(v, float):
        if v != v:
            return "--"
        return f"{v:.{nd}f}"
    return esc(v)


def ci(est, lo, hi, nd: int = 2) -> str:
    if est is None or est != est:
        return "--"
    return f"{est:.{nd}f} [{lo:.{nd}f}, {hi:.{nd}f}]"


def write_table(path: Path, header: list[str], rows: list[list], caption: str, label: str,
                colfmt: str | None = None, size: str = r"\small", raw_cols: set[int] | None = None) -> None:
    raw_cols = raw_cols or set()
    colfmt = colfmt or ("l" + "r" * (len(header) - 1))
    lines = [r"\begin{table}[t]", r"\centering", size, rf"\begin{{tabular}}{{{colfmt}}}", r"\toprule",
             " & ".join(esc(h) if i not in raw_cols else h for i, h in enumerate(header)) + r" \\", r"\midrule"]
    for r in rows:
        lines.append(" & ".join(fmt(x) for x in r) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", rf"\caption{{{esc(caption)}}}", rf"\label{{{label}}}", r"\end{table}", ""]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines))
