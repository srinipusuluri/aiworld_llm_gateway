# LLM Gateway demo kit

Everything here talks to a running gateway over HTTP (plus one direct-DB loader). Nothing under `apps/` is modified.

Defaults target the local demo instance: gateway `http://127.0.0.1:8840`, admin `admin` / `admin-demo-pass`,
demo key `sk-gw-ui-demo-key-0001` (tenant acme, app salesforce-crm). Override with flags or env vars
`GATEWAY_URL`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `DEMO_API_KEY`, `DATABASE_URL`, `API_KEY_PEPPER`.

## 1. Use-case suite (`run_usecases.py`)

Every scenario is named **`UCnn · Type › Subtype › Name`** (source of truth: `docs/use-case-taxonomy.md`, parsed at runtime).

```bash
PY=apps/gateway/.venv/bin/python
$PY demo/run_usecases.py                       # everything (features not built yet are SKIPPED, not failed)
$PY demo/run_usecases.py --only UC03 UC07      # by id
$PY demo/run_usecases.py --type "Data Protection"   # by Type (substring, case-insensitive)
$PY demo/run_usecases.py --subtype "Rate limiting"  # by Subtype
$PY demo/run_usecases.py --list                # list all labels
$PY demo/run_usecases.py --json out.json       # machine-readable results
```
Each scenario prints what was sent, what was expected, `[ok]/[FAIL]` checks with the evidence (headers, gateway meta,
log detail) and PASS/FAIL, then a summary table (ID, result, checks, Type, Subtype, Name). Exit code is non-zero if any
scenario FAILs; SKIPPED (feature endpoint not available yet) never fails the run. Scenarios create their own sandbox
tenant (`ucNN-sandbox`), app, key and policies via the admin API, and revoke/delete them at the end, so they are re-runnable.

Scenario files: `scenarios_core/features/resilience/security.py` (UC01-UC21, UC35), `scenarios_new.py` (UC22-UC28, UC36, UC46: routing
strategies, Anthropic Messages, embeddings, batch, Bedrock, OTLP) and `scenarios_agents.py` (UC29-UC34: tools, approvals, MCP, RAG, moderation).
`scenarios_limits.py` (UC37-UC45: quotas, TPM/spend, concurrency, size caps, run breaker, loop guard, consumer breaker, kill switches, anomaly auto-throttle).
Placeholders remain only for taxonomy rows without a scenario.

Running against a private instance (recommended for the newer scenarios, which need the seeds of a fresh database):
```bash
cd apps/gateway && ENVIRONMENT=local API_KEY_PEPPER=<pepper> JWT_SECRET=<40+ chars> DEMO_API_KEY=sk-gw-<throwaway> \
  ADMIN_USERNAME=admin ADMIN_PASSWORD=<pw> DATABASE_URL=sqlite+aiosqlite:////tmp/uc.db AUTO_MIGRATE=true SEED_DEMO_DATA=true \
  .venv/bin/uvicorn gateway.main:app --port 8880
GATEWAY_URL=http://127.0.0.1:8880 ADMIN_PASSWORD=<pw> DEMO_API_KEY=sk-gw-<throwaway> apps/gateway/.venv/bin/python demo/run_usecases.py
```
* UC22-UC24 and UC27/UC28 mint scratch keys and a high-rpm policy in their own `ucNN-sandbox` tenants (default policy limit is 60 rpm per model). UC29-UC34 use scratch
  apps (`ucNN-<tenant>-app`) inside the seeded acme / globex tenants because the demo key's app is locked to an allow-list.
* Identical repeated prompts trip loop detection (429 `loop_detected`), so scenarios send distinct prompts.
* UC37-UC45 (limits & safety) use scratch keys/apps in `ucNN-sandbox` tenants and key-scoped limit policies (`/admin/limits/policies`), and clean up (policies deleted, keys revoked,
  runs/consumers reset, pauses resumed in `finally`). Limit windows are fixed UTC windows, so UC37/UC38/UC42/UC45 may wait up to ~60 s for a fresh minute / 5-minute bucket.
  UC43 waits a 4 s breaker cooldown; UC44 pauses/resumes (global + provider pauses are platform-admin only and always resumed). They need the F5 limits feature: against an older gateway they fail.
  UC39 needs real overlap: it fires parallel bursts at the 40 ms `mock-echo-b` model. UC45 has no baseline history, so it triggers on the 5-calls/5-min floor.
* UC36 (Bedrock) needs AWS credentials on the gateway for a live call; without them only the possible checks run (models exist, disabled, cleanly refused).
* UC46 starts and stops its own gateway subprocess plus a local OTLP collector; it needs only the venv python and a free port.

Notes
* Scenarios using the shared demo key (UC01, UC02, UC07, UC09, UC10, UC19) consume the key's 60 requests/minute; if you just ran
  `--live`, wait a minute.
* UC35 trips the circuit breaker of the mock provider on purpose. The breaker opens for 30 s and the "tripped" marker lingers
  about an hour (shows as `half_open` under /admin/providers) until a probe succeeds.
* Sandbox tenants (`ucNN-sandbox`) and their apps stay listed after a run (keys are revoked, policies deleted); they are reused on the next run.

## 2. Demo data loader (`load_demo_data.py`)

Generates ~14 days of historical traffic directly in the gateway DB (SQLite or Postgres) so the dashboard, usage, logs and audit
pages are rich.

```bash
$PY demo/load_demo_data.py                     # ~6000 rows, 14 days, seed 42 (idempotent: purges its own rows first)
$PY demo/load_demo_data.py --rows 20000 --days 30 --seed 7
$PY demo/load_demo_data.py --live 150          # additionally fire 150 real calls through the live gateway
$PY demo/load_demo_data.py --show-keys         # print the deterministic demo key secrets
$PY demo/load_demo_data.py --reset-demo        # delete only loader-created rows
$PY demo/load_demo_data.py --db-url sqlite+aiosqlite:///./gateway.db --pepper <API_KEY_PEPPER of that gateway>
```
What you get: tenants acme, globex plus demo tenants **initech** and **umbrella** (umbrella = block-mode PII, private models only);
9 demo applications and 9 demo keys (one rotation story); business-hours/weekend seasonality with growth; ~92% success, ~2% blocked,
~6% errors, ~13% cache hits, fallbacks; per-provider latency distributions; PII counts, guardrail flags; spans and attempts; audit events
(key create/rotate/revoke, policy and guardrail edits, impersonation, denials). Three incidents: an OpenAI outage (fallback burst +
Anthropic latency), a runaway batch job at initech (429 storm) and Gemini timeouts (504s, p95 spike).

Tagging for safe reset: request ids `demo-*`, audit ids `demo-aud-*`, keys `demo_key_*`, apps `demo-*`, policies `demo_pol_*`,
tenants with `data_region = "demo-seed"`. Gateway-generated rows are never touched.
Demo key secrets are deterministic and low-secrecy: use this loader on demo databases only.

## 3. Where to look in the console

Dashboard, Usage, Logs (filter status/model/provider; open a row for spans + attempts), Audit, Keys, Tenants, Policies, Models.
Per-use-case pages are listed in `docs/use-cases.md`.

## 4. Feature data loader (`load_feature_data.py`)

Fills the feature screens (alerts, limits and breakers, tools and approvals, RAG, BYOK, governance, config versions
and drafts, billing reconciliation, backups, feedback) through the **admin HTTP API only** (stdlib, no DB access).

```bash
ADMIN_PASSWORD=admin-demo-pass python3 demo/load_feature_data.py            # idempotent; re-run any time
ADMIN_PASSWORD=... python3 demo/load_feature_data.py --only alerts rag      # selected sections
ADMIN_PASSWORD=... python3 demo/load_feature_data.py --only batch           # opt-in: API-only batch job
ADMIN_PASSWORD=... python3 demo/load_feature_data.py --reset                # remove only what it created
```
Flags: `--base-url` (default `http://127.0.0.1:8840`), `--admin-user`, `--admin-password` (or `ADMIN_PASSWORD`),
`--demo-key`, `--tenant` (default `acme`). Everything it creates is named `demo-` / `demo_` (fake provider keys
`demo-fake-key-NNNN`, fake webhook `https://hooks.example.com/...`, which is blocked as unresolvable so alert history
shows `blocked` deliveries). It sends about 30 chat calls (paced) on first run, uses a dedicated app `demo-batch-runner` with two keys
for the tripped run / consumer breakers, and leaves one clearly labelled `DEMO:` app pause (never a global pause).
Notes: tool approvals expire after 15 minutes, so re-run `--only tools` to refresh the pending one; `--reset` keeps
history rows (logs, audit, config versions, reconciliations, backups); secret references come from the gateway's
`SECRET_REFS` startup setting and cannot be created over the API.
