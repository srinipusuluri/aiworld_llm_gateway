# High availability and disaster recovery

Scope: LLM Gateway deployed with Postgres (primary, optional read replica), a shared KV
(Upstash REST), and 2+ gateway replicas. Related: [incident-response.md](incident-response.md),
[restore.md](restore.md).

## Targets (to be measured, not claims)

These are objectives to design and test against. **Nothing in this repository has measured them
in a real deployment.** `scripts/failover_drill.py` measures only local behaviour (single
process, SQLite, loopback).

| Objective | Starting target | How to measure it for real |
|---|---|---|
| RPO (database) | <= 5 min | Provider PITR/WAL archiving settings; compare newest restorable timestamp with a write marker during a restore drill |
| RPO (archive backups) | = backup interval (e.g. 1 h) | Age of newest `gateway backup`/`/admin/ha/backup` archive |
| RTO (gateway pod loss) | <= 2 min | Kill a pod under load; time to steady error rate |
| RTO (primary DB failover) | <= 15 min | Provider failover or restore drill, stopwatch to first successful chat |
| RTO (restore from archive) | unknown | Run `docs/runbooks/restore.md` against a production-sized copy and record the time |

Record each drill (date, size, measured time) and replace the targets with observed numbers.

## Health model

| Endpoint | Meaning | Use for |
|---|---|---|
| `/health` | process is up (no dependency calls) | liveness / startup |
| `/ready` | dependency-aware: `ok` / `degraded` (200), `not_ready` (503) | readiness, LB membership |
| `/ready?deep=1` (admin) | adds provider reachability (unauthenticated GET to each configured provider base URL; mock never touches the network) | pre-deploy and incident checks, not probes |

Anonymous callers see only `{"status": ...}`; platform/tenant admins see per-check results with
`latency_ms`. Checks: `config`, `db` (ping + a real table read), `migrations` (core schema must
exist; missing feature tables only degrade), `kv`, `replica` (when configured), `providers`
(deep). A hung dependency is cut off after `READY_CHECK_TIMEOUT_S` (default 2 s).

## Failure behaviour (what fails open / closed)

Observed locally by `scripts/failover_drill.py` (see `docs/samples/UC69.json`); real-world timing
will differ.

| Failure | Behaviour | Posture |
|---|---|---|
| KV (Upstash) unreachable | `FailoverKV` switches to per-process MemoryKV and retries the primary every `KV_RETRY_S`. Chat keeps working. `/ready` = 200 `degraded`, `kv.mode = memory-fallback` | **Open.** Rate limits, budgets, breaker state, cache and run counters are per pod until recovery; quota enforcement is weaker. State written to memory is not merged back. Disable with `KV_FALLBACK_MEMORY=false` to fail on KV errors instead |
| Primary DB unreachable | `/ready` 503 (pod leaves rotation), `/health` 200 (pod is not restarted). Data-plane calls fail with **503** `Storage temporarily unavailable` + `Retry-After: 5` (API key lookup needs the DB) | **Closed.** No writes accepted, none silently dropped. Request logs for in-flight calls may be lost if the DB fails mid-request |
| Read replica unreachable | Log list, usage summary and audit list fall back to the primary; replica skipped for `REPLICA_RETRY_S`. `/ready` 200 `degraded` | **Open** to primary (extra primary load; the first fallback read can pay the driver's connect/busy timeout) |
| Primary down, replica up | Admin analytics reads served by the replica (stale); everything else fails closed | Mixed |
| Provider down | Existing fallback chains and circuit breaker (UC06/UC35) | Open via fallback |
| SIGTERM | `/ready` flips to 503 draining, uvicorn stops accepting, in-flight requests finish within `GRACEFUL_SHUTDOWN_S`, then the process exits | Graceful |

Replica reads are used only for analytics/list endpoints. Read-your-writes lookups (get by id,
auth, policy resolution) always use the primary. The gateway does **not** measure replica lag.

## Deploy checklist

1. Postgres with automated backups and PITR; optional read replica (`DATABASE_REPLICA_URL`).
2. Shared KV (`UPSTASH_REDIS_REST_URL/TOKEN`); alert when `/ready` reports `kv.mode=memory-fallback`.
3. >= 3 replicas across zones (`infra/k8s/`), PDB `minAvailable: 2`, HPA min 3.
4. Probes: startup+liveness `/health`, readiness `/ready`. Never point liveness at `/ready`.
5. preStop sleep >= LB deregistration delay; `terminationGracePeriodSeconds` > preStop + `GRACEFUL_SHUTDOWN_S`.
6. Scheduled `gateway backup` (or `/admin/ha/backup`) copied off-host; run `gateway verify-backup` on each; quarterly full restore drill ([restore.md](restore.md)).
7. Same `API_KEY_PEPPER`/`JWT_SECRET`/encryption keys stored in the secret manager, separately from backups.

## Drill

```
apps/gateway/.venv/bin/python scripts/failover_drill.py --port 8871 --json drill.json
```

Starts its own gateway on a free port with temp SQLite DBs and a fake Upstash server; injects KV
stop, exclusive SQLite locks on primary and replica, and SIGTERM during an in-flight request.
It refuses ports 8840/3077. Limits: SQLite lock timing is not Postgres failover; the "replica"
is a snapshot copy, not streaming replication; single process, loopback network. Run an
equivalent game day against staging with the real Postgres/KV before trusting any RTO.
