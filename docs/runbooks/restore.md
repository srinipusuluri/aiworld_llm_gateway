# Backup and restore

Tools: `python -m gateway.cli backup | verify-backup | restore` (run from `apps/gateway`, with
the same environment as the gateway, or pass `--target-url`), and the platform-admin API
`POST /admin/ha/backup`, `GET /admin/ha/backups`, `GET /admin/ha/backups/{name}/download`,
`POST /admin/ha/verify`.

## What is and is not backed up

Included: every gateway table (tenants, applications, API keys, models, routes, policies,
guardrails, templates, request/audit logs, admin users, and all feature tables).
Secrets are exported **exactly as stored**: API key HMAC hashes, admin password hashes and
encrypted BYOK/secret columns stay hashed/encrypted. Treat archives as sensitive anyway
(they contain tenant data and request logs).

NOT included: environment secrets. Without the original `API_KEY_PEPPER` restored API keys
will not verify; without `JWT_SECRET` issued tokens are invalid; without the encryption master
keys encrypted columns cannot be read. KV contents (rate-limit counters, cache, breaker state)
are ephemeral and not backed up.

## Formats

| Format | Created when | Notes |
|---|---|---|
| `sqlite` file copy | SQLite URL (default auto) | sqlite3 online backup API; consistent while the gateway runs |
| `pgdump` (`pg_dump -Fc`) | Postgres and `pg_dump`/`pg_restore` on PATH (default auto) | fastest/most faithful for Postgres; `--format pgdump` |
| `archive` (zip: `manifest.json` + `tables/*.ndjson`) | Postgres without the tools, or `--format archive` | portable across SQLite and Postgres; per-table row counts and SHA-256, manifest checksum; loaded into memory per table |

Archive exports use a single transaction (REPEATABLE READ on Postgres), so tables are mutually
consistent.

## Take and verify a backup

```
cd apps/gateway
python -m gateway.cli backup --out /backups/gw-$(date -u +%Y%m%dT%H%M%SZ).zip --format archive
python -m gateway.cli verify-backup /backups/gw-....zip      # exit 0 = OK
```

`verify-backup` on an archive checks the manifest checksum, every table's checksum and row
count, then **restores into a temporary SQLite DB** and compares counts. On a SQLite file it
runs `PRAGMA integrity_check` and counts rows; on a pg_dump file it lists the TOC with
`pg_restore --list` (it does not restore it).

Or via the API (platform_admin): `POST /admin/ha/backup` writes an archive to `BACKUP_DIR`
(default: temp dir; on serverless/K8s that is ephemeral, so download it immediately) and returns
row counts, SHA-256 and the verification report. `POST /admin/ha/verify` does the same for the
live DB without keeping the file.

## Restore

1. Stop or drain the gateways (or restore into a new database and repoint `DATABASE_URL`).
2. Restore the secrets (`API_KEY_PEPPER`, `JWT_SECRET`, master keys) from the secret manager.
3. Verify the file first: `python -m gateway.cli verify-backup FILE`.
4. Restore:
   ```
   python -m gateway.cli restore --from FILE --target-url "$TARGET_DATABASE_URL"
   ```
   A non-empty target is refused unless `--force` (which clears every gateway table first).
   A SQLite file backup restores only into SQLite; archives restore into SQLite or Postgres;
   pg_dump files go through `pg_restore` (`--force` adds `--clean --if-exists`).
5. Start the gateway; `GET /ready` (admin) must show `db`, `migrations` ok.
6. Smoke test: `scripts/smoke.sh BASE_URL API_KEY` and an admin login.
7. Restore RPO note: data written after the backup is gone; record the backup timestamp as the
   effective recovery point.

## Restore drill (do this regularly)

1. Take a backup from production (or a recent copy).
2. Restore into a scratch database with the exact commands above; time every step.
3. Compare row counts with the manifest (`verify-backup` does), log in, run `smoke.sh`.
4. Record date, DB size, elapsed time and problems. That elapsed time is your measured RTO for
   restore-from-archive; the backup age is your measured RPO. Update `ha-dr.md`.

Round trip is covered by `tests/integration/test_ha.py` (archive and SQLite round trips,
tamper detection, CLI) and demo scenario UC70 (`docs/samples/UC70.json`).

## Known limits

- The archive path loads each table into memory; very large `request_logs` tables should use
  `pg_dump`, or be purged (retention policy) before export.
- `pg_dump` wrapper and Postgres archive export/import were not run against a real Postgres in
  this repo's tests (SQLite only).
- Schema drift: archives restore only into builds that know every table in the manifest
  (unknown tables abort the restore); columns added later receive their defaults.
