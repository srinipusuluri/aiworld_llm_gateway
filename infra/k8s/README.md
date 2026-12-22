# Kubernetes (HA starting point)

Files: `deployment.yaml` (3 replicas, rolling update with `maxUnavailable: 0`, topology spread
across zones and nodes, startup/readiness/liveness probes, preStop drain), `hpa.yaml`
(CPU + memory, slow scale-down), `pdb.yaml` (`minAvailable: 2`), `service.yaml`.

Build and push the image from `apps/gateway/Dockerfile`, create the Secret
`llm-gateway-secrets` (keys listed in `deployment.yaml`), then:

    kubectl apply -f infra/k8s/

Probe contract (see `docs/runbooks/ha-dr.md`):

| Probe | Path | Why |
|---|---|---|
| startup / liveness | `/health` | dependency-free; a DB or KV outage must not restart pods |
| readiness | `/ready` | 503 when DB is down / schema behind / draining; 200 `degraded` when KV is on its in-memory fallback or the replica is down |

Operational notes
- Use Postgres (`DATABASE_URL`) and a shared KV (Upstash REST) so replicas share state. Without
  a shared KV, rate limits, budgets, breaker state and the cache are per pod (and the in-memory
  KV fallback behaves the same way while the KV is down).
- Optional read replica: `DATABASE_REPLICA_URL` serves log list / usage summary / audit list;
  reads fall back to the primary automatically. Replica lag is not monitored by the gateway.
- `terminationGracePeriodSeconds` (45) = preStop sleep (10) + `GRACEFUL_SHUTDOWN_S` (25) + slack.
  Streams longer than that are cut on rollout.
- `readOnlyRootFilesystem` is on: SQLite file paths do not work; `/tmp` is an `emptyDir` used
  only for admin-triggered backup archives (copy them off the pod immediately).
- Add an Ingress with TLS yourself. These manifests were only parsed as YAML (no cluster
  was available, so `kubectl` schema validation and a real rollout were NOT performed).
