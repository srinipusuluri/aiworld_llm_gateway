# Deploying to Vercel

> **Status: NOT deployed.** Deployment needs the repository owner's Vercel login, so nothing
> here has been executed. Every step below must be run by the owner.

Two Vercel projects are created from this one monorepo:

| Project | Root directory | Runtime |
|---|---|---|
| `llm-gateway-api` | `apps/gateway` | Python 3.12 (`.python-version`), entry `api/index.py` |
| `llm-gateway-console` | `apps/console` | Next.js |

## 1. Prerequisites and local checks
```bash
make install && make test                      # gateway tests green
bash scripts/smoke.sh http://localhost:8000 sk-gw-...   # against `make run` (see README)
```

## 2. Install the CLI and log in
```bash
npm i -g vercel
vercel login
```

## 3. Link the two projects
```bash
cd apps/gateway && vercel link      # create project "llm-gateway-api"; root dir is the cwd
cd ../console   && vercel link      # create project "llm-gateway-console"
```
If you use the dashboard Git integration instead, set **Root Directory** to `apps/gateway` and
`apps/console` respectively.

## 4. Database (Neon) and KV (Upstash)
In the Vercel dashboard, project `llm-gateway-api` -> Storage -> Marketplace:
1. Add **Neon Postgres**. It injects `DATABASE_URL` (the code rewrites `postgres://` and
   `postgresql://` to `postgresql+psycopg://`, uses NullPool and disables prepared statements).
2. Add **Upstash Redis**. It injects `KV_REST_API_URL` / `KV_REST_API_TOKEN` (also accepted:
   `UPSTASH_REDIS_REST_URL` / `_TOKEN`). This makes rate limits, cache and circuit breakers
   shared across instances.

## 5. Environment variables (gateway project)
Set for Preview and Production. **Secret** = mark as Sensitive, never commit.

| Variable | Secret | Required | Notes |
|---|---|---|---|
| `API_KEY_PEPPER` | yes | yes | Random 32+ bytes. App refuses to start on Vercel without it. Changing it invalidates all keys. |
| `JWT_SECRET` | yes | yes | Random, >= 32 bytes. |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | password yes | yes | Console/admin login. |
| `DEMO_API_KEY` | yes | no | Seeded demo key `sk-gw-...`; omit in real production. |
| `DATABASE_URL` | yes | yes (real use) | From Neon. Unset = ephemeral demo mode (see pitfalls). |
| `KV_REST_API_URL`, `KV_REST_API_TOKEN` | token yes | recommended | From Upstash. |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `GROQ_API_KEY`, `TOGETHER_API_KEY` | yes | no | Any subset. With none set the mock provider answers. |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | yes | no | Enables the Bedrock provider (Converse / ConverseStream, self-signed SigV4; no boto3). Seeded `bedrock-claude` / `bedrock-llama` models stay disabled until both are set. Their `model_id`s are placeholders: edit via `PUT /admin/models/{alias}` to models enabled in your account. |
| `AWS_SESSION_TOKEN` | yes | no | Optional, for temporary credentials. |
| `AWS_REGION` (or `AWS_DEFAULT_REGION`) | no | no | Bedrock region (default `us-east-1`). |
| `BEDROCK_BASE_URL` | no | no | Override the endpoint (default `https://bedrock-runtime.{region}.amazonaws.com`); for VPC endpoints and tests. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | no | no | Enables OTLP/HTTP JSON trace export: one POST per request to `{endpoint}/v1/traces`, awaited with a 1.5s bound at request end, failures swallowed. Metadata only, never prompts or PII. Unset = disabled. |
| `OTEL_EXPORTER_OTLP_HEADERS` | yes | no | Extra export headers as `k=v,k2=v2` (values URL-decoded), e.g. `authorization=Bearer%20<token>`. Never logged. |
| `OTEL_SERVICE_NAME` | no | no | `service.name` resource attribute (default `llm-gateway`). |
| `CORS_ALLOWED_ORIGINS` | no | no | Comma-separated. Usually unnecessary: the console uses a server-side proxy. |
| `STREAMING_MODE` | no | no | `sse` (default) or `buffered`. |
| `REQUEST_DEADLINE_S` / `PROVIDER_TIMEOUT_S` | no | no | Defaults 50 / 25; keep deadline < 60. |
| `LOG_PROMPTS` | no | no | Keep `false`. |
| `ENVIRONMENT` | no | no | `production` on prod. Fixed dev secrets are used only for `development`/`local`/`test` and never on Vercel; any other value (staging, prd, ...) requires real secrets (`JWT_SECRET` >= 32 bytes). Docker images default to `production`. |
| `SEED_DEMO_DATA` | no | no | Default off in production, on for local/dev. |
| `ENABLE_DOCS` | no | no | `/docs`, `/redoc`, `/openapi.json` are off in production unless `true`. |
| `MAX_BODY_BYTES` | no | no | Request body cap (default 4194304); larger requests get 413. |
| `AUTH_RATE_LIMIT_PER_MIN` | no | no | Login attempts per IP+username per minute (default 10); extra -> 429. |
| `OIDC_AUDIENCE` | no | with OIDC | Required whenever `OIDC_ISSUER` is set. |
| `OIDC_ALLOWED_ROLES` | no | no | Roles an IdP may confer (default `tenant_admin,developer,app,viewer`; `platform_admin` is never accepted unless listed). |

| `GATEWAY_MASTER_KEY` | yes | for BYOK / encrypted logs | Seals tenant provider keys and encrypted log text. Optional `GATEWAY_MASTER_KEY_ID`, `GATEWAY_MASTER_KEYS_PREVIOUS` for rotation. Without it BYOK writes are refused. |
| `CRON_SECRET` | yes | for cron endpoints | `/cron/purge` and `/cron/alerts` return 404 when unset. Vercel Cron sends it as `Authorization: Bearer $CRON_SECRET`. |
| `METRICS_TOKEN` | yes | no | Lets a Prometheus scraper read `/metrics`; otherwise only a platform_admin credential can. |
| `DATABASE_REPLICA_URL`, `KV_FALLBACK_MEMORY`, `READY_CHECK_TIMEOUT_S`, `BACKUP_DIR` | no | no | HA/DR options (see `.env.example`). `BACKUP_DIR` needs a writable path; Vercel's filesystem is ephemeral, so run backups from a machine with the DB URL. |
| `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_RESOURCE` (or `_ENDPOINT`) | key yes | no | Enables the Azure OpenAI adapter. Never run against real Azure by us. |
| `VAULT_ADDR`/`VAULT_TOKEN`, `SECRETS_TTL_S` | token yes | no | For `vault:` secret references. |
| `LIMITS_*` | no | no | Safety limit defaults; see `.env.example`. |

Generate secrets: `python -c "import secrets;print(secrets.token_urlsafe(48))"`.

Add them with `vercel env add NAME production` (and `preview`), or in the dashboard.

## 6. Initialise the database
Run once against the Neon URL from your machine (pull env first):
```bash
cd apps/gateway
vercel env pull .env.vercel --environment=production    # do not commit; delete afterwards
set -a; . ./.env.vercel; set +a
.venv/bin/python -m gateway.cli init-db --seed
rm .env.vercel
```
Tables are also created on first request (`AUTO_MIGRATE=true`), but seeding explicitly is
recommended. Existing databases get the newer columns (`locked`, `locked_models`,
`client_request_id`) added automatically and idempotently by `init-db` / first start. Create real keys with `python -m gateway.cli create-key ...`.

## 6b. Scheduled jobs (cron)
Add to `apps/gateway/vercel.json` only if you want them (not present by default):
```json
{ "crons": [ { "path": "/cron/purge", "schedule": "0 3 * * *" }, { "path": "/cron/alerts", "schedule": "*/5 * * * *" } ] }
```
Vercel Cron issues **GET** requests and adds `Authorization: Bearer $CRON_SECRET` when the project env var `CRON_SECRET` exists; both cron endpoints accept GET and POST with that header. Cron frequency depends on your Vercel plan (Hobby is limited to daily jobs), so check the current limits.

**Batch jobs and eval slices are different.** `POST /v1/batch/jobs/{id}/run` is a POST that needs an API key of the job's tenant, so Vercel Cron (GET, cron secret) cannot drive it, and there is no `/cron/batch` endpoint. Bridge it with an external scheduler (GitHub Actions schedule, a cron host, or a small separate function) that POSTs with the tenant API key until `GET /v1/batch/jobs/{id}` reports `completed`. The same applies to `POST /admin/evals/runs/{id}/continue`, which needs an admin credential. This bridge has not been tested on Vercel.

## 7. Preview deploy and smoke test
```bash
cd apps/gateway && vercel          # prints a preview URL
bash ../../scripts/smoke.sh https://<preview-url> sk-gw-<key>
```
Preview deployments may sit behind Vercel Deployment Protection; use a protection-bypass token
or disable protection for the API project, otherwise you will see Vercel's login page, not the
gateway. All six checks must print PASS.

## 8. Production deploy
```bash
vercel --prod
bash ../../scripts/smoke.sh https://<prod-domain> sk-gw-<key>
```

## 9. Console
In the `llm-gateway-console` project set:
- `GATEWAY_URL=https://<gateway-prod-domain>` (server-side only; the browser never sees it)
- `NEXT_PUBLIC_GATEWAY_PUBLIC_URL=https://<gateway-prod-domain>` (shown in docs/snippets)
- `SESSION_COOKIE_NAME`, `SESSION_MAX_AGE_S` (optional)

Then `cd apps/console && vercel --prod`. Add the console origin to the gateway's
`CORS_ALLOWED_ORIGINS` only if the browser ever calls the gateway directly.

## 10. Use it as an OpenAI plugin
```python
from openai import OpenAI
client = OpenAI(base_url="https://<gateway-prod-domain>/v1", api_key="sk-gw-...")
client.chat.completions.create(model="fast", messages=[{"role": "user", "content": "hi"}])
```
`model` is a gateway alias (see `GET /v1/models`), not a provider model id. More in
`docs/plugin-usage.md`.

## 11. Rollback
```bash
vercel ls                        # find a previous good deployment
vercel rollback <deployment-url> # or Dashboard -> Deployments -> Promote to Production
```
Schema changes are additive (`create_all`), so rolling code back is safe; env-var changes are
not rolled back automatically.

## Pitfalls (also noted in `apps/gateway/api/index.py`)
- **Ephemeral demo mode.** If `DATABASE_URL` is unset on Vercel the app uses sqlite in `/tmp`.
  Data is lost on cold start, differs per instance, and is re-seeded. `/ready` flags this. Demo only.
- **No background tasks.** Work after the response is sent is frozen/killed; all usage and
  audit writes are awaited in-request (slightly higher latency).
- **Per-instance memory approximations.** Without Upstash, rate limits, cache and circuit
  breakers live in each instance's memory, so limits are approximate and not global.
- **Streaming.** SSE through serverless can be buffered or cut by intermediaries. If clients see
  stalls, set `STREAMING_MODE=buffered` (response still ends with `[DONE]`).
- **60 s limit.** `maxDuration` is 60 in `vercel.json`: that is our own setting, not a platform ceiling; limits are higher on paid plans (check Vercel's current docs).
  `REQUEST_DEADLINE_S=50` and `PROVIDER_TIMEOUT_S=25` keep the app under it. Long generations may time out.
- **Cold starts** add latency; the app does no DB or network work at import.
- **Deployment Protection** on previews can block unauthenticated smoke tests.

## Security notes
- **JWTs cannot be revoked within their TTL.** Admin tokens (`/auth/token`) are stateless
  HS256 JWTs; deleting an admin or rotating nothing else will not invalidate one that was
  already issued. Keep `JWT_TTL_MINUTES` short; rotating `JWT_SECRET` revokes all of them at once.
- **API key rotation has no grace period.** `POST /admin/api-keys/{id}/rotate` revokes the old
  key immediately, so clients must switch to the new secret at the same moment (mint a second
  key first if you need an overlap).
- **PII redaction is regex based.** It catches common formats (emails, phone numbers, card and
  government IDs) but not names, free-form addresses or obfuscated values. Treat it as a
  safety net, not a compliance control; use `block` mode and a tenant `min_pii_mode` floor for
  sensitive tenants.
- **`X-Request-ID`**: the gateway always generates its own request id; a client-supplied one is
  stored as `client_request_id` and echoed as `X-Client-Request-ID`.
- **`/ready`** returns only `{"status": ...}` to anonymous callers; details require an admin credential.
