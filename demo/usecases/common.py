"""Shared helpers for the use-case scenarios: config, HTTP wrappers, sandbox tenants, tracker."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8840"
DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASSWORD = "admin-demo-pass"
DEFAULT_API_KEY = "sk-gw-ui-demo-key-0001"
EVIDENCE_MAX = 220

REGISTRY: dict[str, "Scenario"] = {}
TAXONOMY_FILE = Path(__file__).resolve().parents[2] / "docs" / "use-case-taxonomy.md"


def load_taxonomy() -> dict[str, dict]:
    """Parse docs/use-case-taxonomy.md (single source of truth): id -> type/subtype/name/status."""
    out: dict[str, dict] = {}
    try:
        for line in TAXONOMY_FILE.read_text().splitlines():
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) >= 5 and re.fullmatch(r"UC\d+", c[0]):
                out[c[0]] = {"type": c[1], "subtype": c[2], "name": c[3], "status": c[4]}
    except OSError:
        pass
    return out


TAXONOMY = load_taxonomy()


@dataclass
class Scenario:
    id: str
    title: str
    fn: Callable
    type: str = ""
    subtype: str = ""
    name: str = ""
    probe: tuple | None = None  # (method, path) used by placeholder scenarios

    @property
    def label(self) -> str:
        return f"{self.id} \u00b7 {self.type} \u203a {self.subtype} \u203a {self.name}"


def scenario(uc_id: str, title: str = ""):
    """Register `fn(env, t)` as a scenario; Type/Subtype/Name come from docs/use-case-taxonomy.md."""
    def deco(fn):
        tx = TAXONOMY.get(uc_id, {})
        REGISTRY[uc_id] = Scenario(uc_id, title, fn, tx.get("type", "Uncategorised"), tx.get("subtype", "-"),
                                   tx.get("name", title))
        return fn
    return deco


class Skip(Exception):
    """Raised by a scenario when its feature is not available yet."""


# Placeholders for taxonomy rows whose feature/scenario is not built yet: (method, probe path) or None
PLACEHOLDER_PROBES = {
    "UC22": None, "UC23": None, "UC24": None, "UC25": ("POST", "/v1/messages"), "UC26": ("POST", "/v1/embeddings"),
    "UC27": ("POST", "/v1/batch/chat"), "UC28": ("GET", "/admin/batch-jobs"), "UC29": ("GET", "/admin/tools"),
    "UC30": ("GET", "/admin/approvals"), "UC31": ("POST", "/mcp"), "UC32": ("GET", "/admin/knowledge-bases"),
    "UC33": ("GET", "/admin/knowledge-bases"), "UC34": ("POST", "/admin/moderation/test"), "UC36": None,
    "UC37": ("GET", "/admin/quotas"), "UC38": ("GET", "/admin/quotas"), "UC39": ("GET", "/admin/quotas"),
    "UC40": ("GET", "/admin/quotas"), "UC41": ("GET", "/admin/run-limits"), "UC42": ("GET", "/admin/run-limits"),
    "UC43": ("GET", "/admin/abuse"), "UC44": ("GET", "/admin/kill-switches"), "UC45": ("GET", "/admin/anomaly"),
    "UC46": None,
}


def register_placeholders() -> None:
    for uc_id, probe in PLACEHOLDER_PROBES.items():
        if uc_id in REGISTRY or uc_id not in TAXONOMY:
            continue
        tx = TAXONOMY[uc_id]

        def fn(env, t, probe=probe, tx=tx):
            msg = "feature not available yet"
            if probe:
                st = env.admin(probe[0], probe[1], json={}).status
                if st not in (404, 405):
                    msg = f"endpoint {probe[1]} responds ({st}) but this scenario is not written yet"
                else:
                    msg = f"feature not available yet ({probe[0]} {probe[1]} -> {st})"
            raise Skip(msg)
        REGISTRY[uc_id] = Scenario(uc_id, tx["name"], fn, tx["type"], tx["subtype"], tx["name"], probe)


class R:
    """Thin response wrapper."""

    def __init__(self, r: httpx.Response):
        self.r, self.status, self.h = r, r.status_code, r.headers

    @property
    def json(self) -> Any:
        try:
            return self.r.json()
        except Exception:  # noqa: BLE001
            return {}

    @property
    def code(self) -> str | None:
        j = self.json
        return (j.get("error") or {}).get("code") if isinstance(j, dict) else None

    @property
    def gw(self) -> dict:
        return self.json.get("gateway", {}) if isinstance(self.json, dict) else {}

    @property
    def text(self) -> str:
        try:
            return self.json["choices"][0]["message"]["content"] or ""
        except Exception:  # noqa: BLE001
            return ""

    @property
    def rid(self) -> str:
        return self.h.get("x-request-id", "")

    def short(self) -> str:
        if self.status >= 400:
            return f"{self.status} {self.code}"
        return f"{self.status}"


@dataclass
class Sandbox:
    tenant: str
    app: str
    key: str
    key_id: str


class Env:
    def __init__(self, base_url: str, admin_user: str, admin_password: str, api_key: str):
        self.base, self.admin_user, self.admin_password, self.demo_key = (
            base_url.rstrip("/"), admin_user, admin_password, api_key)
        self.http = httpx.Client(base_url=self.base, timeout=60)
        self._token: str | None = None
        self.run_id = secrets.token_hex(3)

    # ---- auth + raw calls
    def token(self) -> str:
        if not self._token:
            r = self.http.post("/auth/token", json={"username": self.admin_user,
                                                    "password": self.admin_password})
            r.raise_for_status()
            self._token = r.json()["access_token"]
        return self._token

    def admin(self, method: str, path: str, tenant: str | None = None, **kw) -> R:
        h = {"Authorization": f"Bearer {self.token()}", **kw.pop("headers", {})}
        if tenant:
            h["X-Gateway-Tenant"] = tenant
        return R(self.http.request(method, path, headers=h, **kw))

    def as_key(self, key: str, method: str, path: str, **kw) -> R:
        h = {"X-API-Key": key, **kw.pop("headers", {})}
        return R(self.http.request(method, path, headers=h, **kw))

    def chat(self, key: str, model: str, content: str | None = None, *, messages=None,
             headers=None, **extra) -> R:
        body = {"model": model, "messages": messages or [{"role": "user", "content": content}],
                **extra}
        return self.as_key(key, "POST", "/v1/chat/completions", json=body, headers=headers or {})

    def log(self, request_id: str) -> dict:
        return self.admin("GET", f"/admin/logs/{request_id}").json

    # ---- sandbox resources
    def sandbox(self, t: "T", uc: str, *, pii_mode="redact", blocked_terms=None,
                roles=("app",), unique_app=False, extra_guard: dict | None = None) -> Sandbox:
        tid = f"{uc.lower()}-sandbox"
        if self.admin("GET", f"/admin/tenants/{tid}").status == 404:
            r = self.admin("POST", "/admin/tenants", json={"id": tid, "name": f"[{uc}] use-case sandbox"})
            assert r.status == 201, r.r.text
        guard = {"pii_mode": pii_mode, "blocked_terms": blocked_terms or [], **(extra_guard or {})}
        self.admin("PUT", f"/admin/tenants/{tid}/guardrails", json=guard).r.raise_for_status()
        app = f"{uc.lower()}-app" + (f"-{self.run_id}" if unique_app else "")
        r = self.admin("POST", f"/admin/tenants/{tid}/applications",
                       json={"id": app, "name": f"{uc} app", "allowed_models": ["*"]})
        if r.status == 409:
            self.admin("PATCH", f"/admin/applications/{app}", json={"status": "active"})
        sb = self.add_key(tid, app, roles)
        t.defer(lambda: self.admin("PUT", f"/admin/tenants/{tid}/guardrails", json={}))
        return sb

    def add_key(self, tid: str, app: str, roles=("app",), name: str | None = None) -> Sandbox:
        r = self.admin("POST", "/admin/api-keys", json={
            "name": name or f"{app}-{'-'.join(roles)}-{self.run_id}", "application_id": app,
            "tenant_id": tid, "roles": list(roles)})
        assert r.status == 201, r.r.text
        return Sandbox(tid, app, r.json["secret"], r.json["key"]["id"])

    def revoke(self, key_id: str) -> None:
        self.admin("DELETE", f"/admin/api-keys/{key_id}")

    def make_policy(self, t: "T", tid: str, **fields) -> dict:
        r = self.admin("POST", "/admin/policies", json={"tenant_id": tid, **fields})
        assert r.status == 201, r.r.text
        pid = r.json["id"]
        t.defer(lambda: self.admin("DELETE", f"/admin/policies/{pid}"))
        return r.json


class T:
    """Per-scenario tracker: prints what was sent / expected / happened and records checks."""

    def __init__(self, sc: Scenario, env: Env):
        self.sc, self.env = sc, env
        self.checks: list[tuple[str, bool, str]] = []
        self.evidence: dict[str, Any] = {}
        self._cleanups: list[Callable] = []
        self.error: str | None = None
        self.skipped: str | None = None

    def header(self):
        print(f"\n{'=' * 78}\n{self.sc.label}\n{'=' * 78}")

    def sent(self, text: str):
        print(f"  sent     : {text}")

    def expected(self, text: str):
        print(f"  expected : {text}")

    def check(self, label: str, ok: bool, actual: Any = "") -> bool:
        a = str(actual)
        a = a if len(a) <= EVIDENCE_MAX else a[:EVIDENCE_MAX] + "..."
        self.checks.append((label, bool(ok), a))
        print(f"   [{'ok' if ok else 'FAIL'}] {label}" + (f"  <- {a}" if a else ""))
        return bool(ok)

    def ev(self, label: str, value: Any):
        v = value if isinstance(value, str) else json.dumps(value, default=str)
        self.evidence[label] = value
        print(f"   evidence {label}: {v if len(v) <= EVIDENCE_MAX else v[:EVIDENCE_MAX] + '...'}")

    def defer(self, fn: Callable):
        self._cleanups.append(fn)

    def cleanup(self):
        for fn in reversed(self._cleanups):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                print(f"   (cleanup warning: {e})")

    @property
    def passed(self) -> bool:
        return self.skipped is None and self.error is None and bool(self.checks) and all(c[1] for c in self.checks)

    def result(self, secs: float) -> dict:
        return {"id": self.sc.id, "type": self.sc.type, "subtype": self.sc.subtype, "name": self.sc.name,
                "title": self.sc.label, "passed": self.passed, "skipped": self.skipped,
                "seconds": round(secs, 2), "error": self.error, "evidence": self.evidence,
                "checks": [{"label": a, "ok": b, "actual": c} for a, b, c in self.checks]}


def run_scenario(sc: Scenario, env: Env) -> dict:
    t = T(sc, env)
    t.header()
    t0 = time.time()
    try:
        sc.fn(env, t)
    except Skip as e:
        t.skipped = str(e)
        print(f"   SKIPPED: {t.skipped}")
    except Exception as e:  # noqa: BLE001
        t.error = f"{type(e).__name__}: {e}"
        print(f"   [FAIL] scenario raised {t.error}")
        traceback.print_exc(limit=3)
    finally:
        t.cleanup()
    if t.skipped:
        return t.result(time.time() - t0)
    print(f"  -> {'PASS' if t.passed else 'FAIL'}  ({sum(c[1] for c in t.checks)}/{len(t.checks)} checks)")
    return t.result(time.time() - t0)


def env_from_args(args) -> Env:
    return Env(args.base_url, args.admin_user, args.admin_password, args.api_key)


def env_default(name: str, default: str) -> str:
    return os.environ.get(name, default)
