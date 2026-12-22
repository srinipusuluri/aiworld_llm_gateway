"""E12 engineering metrics: LOC per package, test counts, endpoint count, coverage (full only)."""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from common import tex
from common.envinfo import GATEWAY_DIR, GATEWAY_PY, ROOT
from common.procs import WORK
from figgen import style
from figgen.style import PAL, SINGLE

NAME = "E12"
TITLE = "Engineering metrics"
CAPTIONS = {
    "fig_e12_loc": "Source lines of code (non-blank, non-comment) per gateway package, and test lines of code.",
}
SKIP = {"node_modules", "__pycache__", ".venv", ".next", ".pytest_cache", ".ruff_cache", "dist", ".work", ".git"}


def count_file(p: Path) -> tuple[int, int, int]:
    """(code, comment, blank) for .py / .ts / .tsx (line-based, docstring lines counted as comments)."""
    code = comment = blank = 0
    in_doc = False
    in_block = False
    py = p.suffix == ".py"
    for line in p.read_text(errors="ignore").splitlines():
        s = line.strip()
        if not s:
            blank += 1
            continue
        if py:
            if in_doc:
                comment += 1
                if s.count('"""') % 2 == 1 or s.count("'''") % 2 == 1:
                    in_doc = False
                continue
            if s.startswith(('"""', "'''")):
                comment += 1
                if not (len(s) > 3 and (s.endswith('"""') or s.endswith("'''"))):
                    in_doc = True
                continue
            if s.startswith("#"):
                comment += 1
                continue
        else:
            if in_block:
                comment += 1
                if "*/" in s:
                    in_block = False
                continue
            if s.startswith("/*"):
                comment += 1
                in_block = "*/" not in s
                continue
            if s.startswith("//"):
                comment += 1
                continue
        code += 1
    return code, comment, blank


def loc(root: Path, exts=(".py",)) -> dict:
    files = [p for p in root.rglob("*") if p.suffix in exts and not (SKIP & set(p.relative_to(root).parts))]
    c = cm = b = 0
    for p in files:
        x = count_file(p)
        c += x[0]
        cm += x[1]
        b += x[2]
    return {"files": len(files), "code": c, "comment": cm, "blank": b}


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg}
    gw = GATEWAY_DIR / "gateway"
    pk = {}
    for d in sorted(p for p in gw.iterdir() if p.is_dir() and p.name not in SKIP):
        pk[d.name] = loc(d)
    top = [p for p in gw.glob("*.py")]
    pk["(top-level modules)"] = {"files": len(top), **dict(zip(("code", "comment", "blank"), map(sum, zip(*[count_file(p) for p in top]))))} if top else {"files": 0, "code": 0, "comment": 0, "blank": 0}
    out["gateway_loc_by_package"] = pk
    out["gateway_loc_total"] = loc(gw)
    out["tests_loc"] = {d.name: loc(d) for d in sorted((GATEWAY_DIR / "tests").iterdir()) if d.is_dir() and d.name not in SKIP}
    out["tests_loc_total"] = loc(GATEWAY_DIR / "tests")
    ts = {}
    for name, path in (("console (apps/console/src)", ROOT / "apps" / "console" / "src"), ("packages/sdk-ts", ROOT / "packages" / "sdk-ts"),
                       ("packages/mcp-server", ROOT / "packages" / "mcp-server")):
        if path.exists():
            ts[name] = loc(path, (".ts", ".tsx"))
    out["typescript_loc"] = ts
    # test counts (collection only; never executes tests)
    try:
        r = subprocess.run([str(GATEWAY_PY), "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"], cwd=GATEWAY_DIR,
                           capture_output=True, text=True, timeout=300, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        cnt = Counter()
        for line in r.stdout.splitlines():
            m = re.match(r"tests/(\w+)/", line)
            if m and "::" in line:
                cnt[m.group(1)] += 1
        out["test_counts"] = {"by_suite": dict(cnt), "total": sum(cnt.values()), "collect_returncode": r.returncode,
                              "collect_tail": r.stdout.strip().splitlines()[-2:] + r.stderr.strip().splitlines()[-3:]}
    except Exception as e:  # noqa: BLE001
        out["test_counts"] = {"error": repr(e)}
    # endpoints from a freshly generated OpenAPI document (never overwrites docs/openapi.json)
    WORK.mkdir(exist_ok=True)
    spec = WORK / "openapi_regenerated.json"
    try:
        subprocess.run([str(GATEWAY_PY), str(GATEWAY_DIR / "scripts" / "export_openapi.py"), str(spec)], cwd=GATEWAY_DIR, check=True,
                       capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONPATH": str(GATEWAY_DIR)})
        doc = json.loads(spec.read_text())
        src = "regenerated"
    except Exception as e:  # noqa: BLE001
        doc = json.loads((ROOT / "docs" / "openapi.json").read_text())
        src = f"docs/openapi.json (regeneration failed: {e!r})"
    ops = [(p, m) for p, v in doc["paths"].items() for m in v if m in ("get", "post", "put", "patch", "delete")]
    groups = Counter()
    for p, m in ops:
        seg = p.strip("/").split("/")
        g = "/".join(seg[:2]) if seg[0] in ("v1", "admin") and len(seg) > 1 else seg[0]
        groups[g] += 1
    committed = json.loads((ROOT / "docs" / "openapi.json").read_text()) if (ROOT / "docs" / "openapi.json").exists() else {}
    c_ops = sum(1 for p, v in committed.get("paths", {}).items() for m in v if m in ("get", "post", "put", "patch", "delete"))
    out["endpoints"] = {"source": src, "paths": len(doc["paths"]), "operations": len(ops), "by_group": dict(groups.most_common()),
                        "committed_docs_openapi_operations": c_ops, "committed_spec_stale": c_ops != len(ops)}
    out["coverage"] = None
    if cfg.get("coverage"):
        cj = WORK / "coverage.json"
        env = {**os.environ, "COVERAGE_FILE": str(WORK / ".coverage")}
        r = subprocess.run([str(GATEWAY_PY), "-m", "pytest", "-q", "--cov=gateway", f"--cov-report=json:{cj}", "-p", "no:cacheprovider"],
                           cwd=GATEWAY_DIR, capture_output=True, text=True, timeout=3600, env=env)
        tail = r.stdout.strip().splitlines()[-6:]
        data = json.loads(cj.read_text()) if cj.exists() else {}
        files = data.get("files", {})
        by_pkg = defaultdict(lambda: [0, 0])
        for f, v in files.items():
            parts = f.split("/")
            pkg = parts[1] if len(parts) > 2 and parts[0] == "gateway" else "(top-level)"
            by_pkg[pkg][0] += v["summary"]["covered_lines"]
            by_pkg[pkg][1] += v["summary"]["num_statements"]
        out["coverage"] = {"returncode": r.returncode, "pytest_tail": tail, "totals": data.get("totals", {}),
                           "by_package_pct": {k: (100 * a / b if b else None) for k, (a, b) in sorted(by_pkg.items())}}
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    pk = {k: v["code"] for k, v in res["gateway_loc_by_package"].items()}
    names = sorted(pk, key=lambda k: -pk[k])
    fig, ax = style.plt.subplots(figsize=(3.45, 3.2))
    ax.barh(range(len(names)), [pk[n] for n in names], color=PAL[2], edgecolor="black", linewidth=0.3)
    ax.set_yticks(range(len(names)))
    ax.set_yticklabels(names, fontsize=6)
    ax.invert_yaxis()
    ax.set_xlabel("code lines (non-blank, non-comment)")
    fig.tight_layout()
    return style.save(fig, figdir, "fig_e12_loc", suffix)


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    rows = [[k, v["files"], v["code"], v["comment"]] for k, v in sorted(res["gateway_loc_by_package"].items(), key=lambda kv: -kv[1]["code"])]
    t = res["gateway_loc_total"]
    rows.append(["total gateway", t["files"], t["code"], t["comment"]])
    tt = res["tests_loc_total"]
    rows.append(["tests (all suites)", tt["files"], tt["code"], tt["comment"]])
    for k, v in res["typescript_loc"].items():
        rows.append([k + " [TS]", v["files"], v["code"], v["comment"]])
    tex.write_table(tabdir / f"tab_e12_loc{suffix}.tex", ["Package", "Files", "Code lines", "Comment lines"], rows,
                    "Source size by package (simple line-based counter).", "tab:e12-loc", colfmt="lrrr", size=r"\scriptsize")
    e = res["endpoints"]
    tc = res["test_counts"]
    rows = [["API operations (OpenAPI)", e["operations"]], ["API paths", e["paths"]], ["tests collected", tc.get("total")]]
    rows += [[f"tests: {k}", v] for k, v in tc.get("by_suite", {}).items()]
    cov = res.get("coverage")
    if cov and cov.get("totals"):
        rows.append(["line coverage (%)", cov["totals"].get("percent_covered")])
    tex.write_table(tabdir / f"tab_e12_summary{suffix}.tex", ["Metric", "Value"], rows, "Engineering summary.", "tab:e12-summary", colfmt="lr")
    return [f"tab_e12_loc{suffix}.tex", f"tab_e12_summary{suffix}.tex"]


def summary_md(res: dict) -> str:
    e, tc = res["endpoints"], res["test_counts"]
    L = [f"- gateway code lines: {res['gateway_loc_total']['code']} in {res['gateway_loc_total']['files']} files; tests: {res['tests_loc_total']['code']} lines",
         f"- tests collected: {tc.get('total')} {tc.get('by_suite')}", f"- API operations: {e['operations']} ({e['source']}); committed docs/openapi.json has {e['committed_docs_openapi_operations']} (stale: {e['committed_spec_stale']})"]
    if res.get("coverage"):
        L.append(f"- coverage: {res['coverage'].get('totals', {}).get('percent_covered')}%")
    else:
        L.append("- coverage: skipped (quick mode)")
    return "\n".join(L)
