"""UC55 secret references, UC56 per-tenant provider keys (BYOK), UC57 Azure OpenAI adapter.

Chat-phase checks hit a provider endpoint, so they only run when the gateway under test points
at the local fake upstream (demo/fake_upstream.py, OPENAI_BASE_URL / AZURE_OPENAI_ENDPOINT) and
UC_FAKE_UPSTREAM=1 is exported for the runner. Otherwise those checks are skipped, so a run
against a real-provider deployment never spends a tenant key or calls Azure.
"""
from __future__ import annotations

import json
import os
import tempfile

from .common import Env, T, scenario

FAKE = os.environ.get("UC_FAKE_UPSTREAM") == "1"
TENANT_KEY = "sk-demo-tenant-own-key-7777"
ROTATED_KEY = "sk-demo-tenant-rotated-key-8888"


def _no_leak(t: T, label: str, secret: str, *responses) -> None:
    blob = " ".join(r.r.text for r in responses)
    t.check(label, secret not in blob and "ciphertext" not in blob, "value absent from responses")


@scenario("UC55", "Secret references: env/file/Vault/AWS Secrets Manager, masked admin view")
def uc55(env: Env, t: T):
    t.sent("list references, then test-resolve env/file/vault/awssm references, a missing one, "
           "an out-of-bounds file, and rotate a reference")
    t.expected("values never appear; ok/fail + error code only; masked reference strings; "
               "rotation bumps the version")
    path_value = os.environ.get("PATH", "")
    r = env.admin("GET", "/admin/secrets/references")
    t.check("platform admin can list references", r.status == 200 and isinstance(r.json, list),
            r.short())
    t.ev("references", [{k: x[k] for k in ("name", "scheme", "reference")} for x in r.json])
    t.check("references are masked (no raw locator or value)",
            all("***" in x["reference"] for x in r.json) and "sk-" not in r.r.text, r.r.text[:120])
    tenant_admin = env.add_key("acme", "salesforce-crm", ("tenant_admin",),
                               name=f"uc55-tadmin-{env.run_id}")
    t.defer(lambda: env.revoke(tenant_admin.key_id))
    r2 = env.as_key(tenant_admin.key, "GET", "/admin/secrets/references")
    t.check("tenant_admin cannot read the secrets API", r2.status == 403, r2.short())

    r = env.admin("POST", "/admin/secrets/test-resolve", json={"ref": "env:PATH"})
    t.check("env: reference resolves (ok only, no value)",
            r.status == 200 and r.json["ok"] is True and path_value not in r.r.text, r.json)
    r = env.admin("POST", "/admin/secrets/test-resolve", json={"ref": "env:UC55_NOT_SET_ANYWHERE"})
    t.check("missing reference -> ok=false, error=not_found",
            r.json.get("ok") is False and r.json.get("error") == "not_found", r.json)
    d = os.environ.get("UC55_SECRETS_DIR") or tempfile.gettempdir()
    r = env.admin("POST", "/admin/secrets/test-resolve", json={"ref": "file:/etc/passwd"})
    t.check("file: outside allowed secret dirs is rejected (400)", r.status == 400, r.short())
    if FAKE:
        r = env.admin("POST", "/admin/secrets/test-resolve", json={"ref": "vault:demo/openai#api_key"})
        t.check("vault: (KV v2) reference resolves", r.json.get("ok") is True
                and "vault-secret-value" not in r.r.text, r.json)
        r = env.admin("POST", "/admin/secrets/test-resolve",
                      json={"ref": "awssm:demo/openai#api_key"})
        t.check("awssm: (SigV4 GetSecretValue) reference resolves", r.json.get("ok") is True
                and "awssm-secret-value" not in r.r.text, r.json)
        r = env.admin("POST", "/admin/secrets/test-resolve", json={"ref": "vault:demo/nope#api_key"})
        t.check("vault: missing path -> not_found", r.json.get("error") == "not_found", r.json)
        names = {x["name"] for x in env.admin("GET", "/admin/secrets/references").json}
        if "openai_api_key" in names:
            r1 = env.admin("POST", "/admin/secrets/rotate", json={"name": "openai_api_key"})
            r2 = env.admin("POST", "/admin/secrets/rotate", json={"name": "openai_api_key"})
            t.check("rotate re-fetches and bumps version (value never returned)",
                    r1.json.get("ok") and r2.json["version"] == r1.json["version"] + 1, r2.json)
    t.ev("allowed_file_dir_hint", d)
    audit = env.admin("GET", "/admin/audit", params={"limit": 20})
    t.check("test-resolve/rotate are audited", "secrets:" in audit.r.text, audit.short())


@scenario("UC56", "BYOK: per-tenant provider key, encrypted at rest, tenant key wins")
def uc56(env: Env, t: T):
    sb = env.sandbox(t, "UC56")
    adm = env.add_key(sb.tenant, sb.app, ("tenant_admin",))
    other = env.sandbox(t, "UC56B")
    for k in (sb, adm, other):
        t.defer(lambda k=k: env.revoke(k.key_id))
    t.defer(lambda: env.as_key(adm.key, "DELETE", "/admin/byok/keys/openai"))
    t.sent("tenant_admin PUTs its own OpenAI key; app calls chat before/after; rotate; disable; "
           "another tenant tries to read it")
    t.expected("write-only masked key; tenant key used instead of platform key; other tenant "
               "isolated; nothing secret in responses")
    r = env.as_key(adm.key, "PUT", "/admin/byok/keys/openai",
                   json={"api_key": TENANT_KEY, "label": "demo key"})
    t.check("PUT key -> 200 with masked last4", r.status == 200 and r.json["masked"] == "****7777",
            r.json)
    t.ev("stored_record", r.json)
    _no_leak(t, "response carries no key / ciphertext", TENANT_KEY, r)
    g = env.as_key(adm.key, "GET", "/admin/byok/keys")
    _no_leak(t, "GET list is masked too", TENANT_KEY, g)
    t.check("record shows sealing key id (gwe1 master key)", g.json[0]["key_id"] != "", g.json[0]["key_id"])
    cross = env.as_key(other.key, "GET", "/admin/byok/keys", headers={})
    t.check("app role cannot list BYOK keys", cross.status == 403, cross.short())
    oadm = env.add_key(other.tenant, other.app, ("tenant_admin",))
    t.defer(lambda: env.revoke(oadm.key_id))
    t.check("other tenant sees none of it",
            env.as_key(oadm.key, "GET", "/admin/byok/keys").json == [], "[]")
    x = env.as_key(oadm.key, "GET", f"/admin/byok/keys?tenant_id={sb.tenant}")
    t.check("other tenant naming ours -> 403 tenant_access_denied", x.status == 403, x.short())
    bad = env.as_key(adm.key, "PUT", "/admin/byok/keys/bedrock", json={"api_key": TENANT_KEY})
    t.check("unsupported provider rejected (400)", bad.status == 400, bad.short())
    if FAKE:
        r = env.chat(sb.key, "gpt-4o-mini", "who serves me?")
        t.check("chat uses the TENANT key (…7777)", r.status == 200 and "ending-7777" in r.text,
                r.text)
        r = env.chat(other.key, "gpt-4o-mini", "who serves me?")
        t.check("other tenant still on the platform key", r.status == 200
                and "ending-7777" not in r.text, r.text)
        _no_leak(t, "chat response never echoes the key", TENANT_KEY, r)
        env.as_key(adm.key, "PUT", "/admin/byok/keys/openai", json={"api_key": ROTATED_KEY})
        r = env.chat(sb.key, "gpt-4o-mini", "again")
        t.check("rotated tenant key takes effect immediately (…8888)", "ending-8888" in r.text,
                r.text)
        env.as_key(adm.key, "PATCH", "/admin/byok/keys/openai", json={"status": "disabled"})
        r = env.chat(sb.key, "gpt-4o-mini", "after disable")
        t.check("disabled key -> platform key again", "ending-8888" not in r.text
                and "ending-7777" not in r.text, r.text)
        rot = env.as_key(adm.key, "POST", "/admin/byok/rotate-master")
        t.check("master-key rotation endpoint reports counts", rot.status == 200
                and "active_key_id" in rot.json, rot.json)
    d = env.as_key(adm.key, "DELETE", "/admin/byok/keys/openai")
    t.check("DELETE -> 204", d.status == 204, d.short())


@scenario("UC57", "Azure OpenAI deployment adapter: chat, stream, embeddings")
def uc57(env: Env, t: T):
    models = env.admin("GET", "/admin/models")
    aliases = {m["alias"] for m in models.json} if models.status == 200 else set()
    t.check("azure-gpt-4o / azure-embed seeded", {"azure-gpt-4o", "azure-embed"} <= aliases,
            sorted(a for a in aliases if a.startswith("azure")))
    prov = env.admin("GET", "/admin/providers")
    az = [p for p in prov.json if p.get("name") == "azure_openai"] if prov.status == 200 else []
    t.check("azure_openai listed as a provider", bool(az), az[:1])
    t.ev("azure_provider", az[:1])
    if not FAKE:
        t.check("chat phase skipped (needs UC_FAKE_UPSTREAM=1 + fake upstream)", True, "skipped")
        return
    sb = env.sandbox(t, "UC57")
    t.defer(lambda: env.revoke(sb.key_id))
    t.sent("chat, streaming chat and embeddings against the azure-* aliases")
    t.expected("deployment name in the URL, api-version query, api-key header, usage mapped")
    r = env.chat(sb.key, "azure-gpt-4o", "hello azure")
    t.check("chat via deployment 'gpt-4o'", r.status == 200 and "azure deployment=gpt-4o" in r.text
            and "api-version=" in r.text, r.text)
    t.check("usage mapped from Azure response", r.json["usage"]["total_tokens"] == 12,
            r.json["usage"])
    s = env.http.post("/v1/chat/completions", headers={"X-API-Key": sb.key}, json={
        "model": "azure-gpt-4o", "stream": True,
        "messages": [{"role": "user", "content": "stream please"}]})
    chunks = [json.loads(line[6:]) for line in s.text.splitlines()
              if line.startswith("data: ") and line != "data: [DONE]"]
    text = "".join((c.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                   for c in chunks if c.get("choices"))
    t.check("SSE stream relayed", s.status_code == 200 and "azure deployment=gpt-4o" in text, text)
    e = env.as_key(sb.key, "POST", "/v1/embeddings",
                   json={"model": "azure-embed", "input": ["a", "b"]})
    t.check("embeddings via Azure deployment", e.status == 200 and len(e.json["data"]) == 2
            and len(e.json["data"][0]["embedding"]) == 3, e.short())
    t.check("no Azure key in any response", "api-key" not in (r.r.text + e.r.text).lower(), "")
