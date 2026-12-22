# Incident response

First five minutes. Replace severities/roles with your org's.

## 1. Triage

1. `GET /health` (200 = process up) and `GET /ready` (anonymous: status only; with an admin token
   you get per-check results and latencies):
   ```
   curl -s -H "Authorization: Bearer $ADMIN_TOKEN" "$BASE/ready?deep=1" | jq '.status,.failed_critical,.impaired,.checks'
   ```
2. Interpret:

| `/ready` | Meaning | Go to |
|---|---|---|
| 200 `ok` | dependencies healthy; look at providers, limits, recent deploys | section 3 |
| 200 `degraded`, `impaired: ["kv"]` | KV on in-memory fallback (per-pod limits) | 2a |
| 200 `degraded`, `impaired: ["replica"]` | replica down, reads on primary | 2b |
| 200 `degraded`, `impaired: ["providers"]` (deep) | upstream provider unreachable from the gateway | 3 |
| 200 `degraded`, `impaired: ["config"]` | config warning (ephemeral storage, implicit mock fallback, memory KV in prod) | fix config |
| 200 `degraded`, `impaired: ["migrations"]` | feature table/column missing | `gateway init-db` |
| 503 `not_ready`, `db` failed | primary DB down/hung | 2c |
| 503 `not_ready`, `migrations` failed | core schema missing/behind | `python -m gateway.cli init-db` |
| 503 `not_ready`, `draining: true` | pod is shutting down (expected during rollout) | wait / check rollout |

3. `GET /admin/ha/status` (platform admin): KV failovers/recoveries/last_error, replica fallbacks.

## 2. Dependency incidents

**2a KV down.** Traffic still flows. Risk: rate limits, budgets and loop/abuse detection are
per pod, so a runaway client can exceed limits by roughly the replica count. Mitigate: lower
replicas' RPM defaults, use kill switches (`/admin/limits`), restore KV. Recovery is automatic
(`KV_RETRY_S`); `/ready` returns to `ok`. Counters accumulated in memory are discarded.

**2b Replica down.** No user impact; analytics queries hit the primary. Watch primary load.

**2c Primary DB down.** Data-plane calls return 503 + `Retry-After`; `/ready` 503 removes pods
from rotation; pods are NOT restarted by liveness. Fix the database (provider failover/PITR,
see [ha-dr.md](ha-dr.md)). Do not scale gateways up. If the data is lost or corrupt: [restore.md](restore.md).
After recovery confirm `/ready` ok and run `scripts/smoke.sh`.

## 3. Provider incidents

Check `/admin/providers` (circuit state), fallback usage in `/admin/logs?status=error`. Pause a
provider with the kill switch if it is misbehaving; add fallbacks to affected aliases. Mock
provider answers silently when `MOCK_FALLBACK` is implied and no keys are set (flagged in
`/ready` admin view as `mock_fallback_active`).

## 4. Bad deploy

`kubectl rollout undo deployment/llm-gateway`; the PDB and `maxUnavailable: 0` keep capacity.
If a schema change is involved, restore may be needed ([restore.md](restore.md)); schema
changes here are additive (`create_all` + idempotent column adds).

## 5. Suspected key or data compromise

Revoke keys (`DELETE /admin/api-keys/{id}`), rotate `JWT_SECRET` (invalidates sessions),
review `/admin/audit`. Backups hold hashed secrets and tenant data: restrict and audit access.
Rotating `API_KEY_PEPPER` invalidates every API key (they must be reissued).

## 6. After the incident

Write down timeline, detection time, mitigation time. If a failover or restore happened, record
the measured RTO/RPO in [ha-dr.md](ha-dr.md) (replace the targets with observed numbers).
Re-run `scripts/failover_drill.py` locally after changing failover code.
