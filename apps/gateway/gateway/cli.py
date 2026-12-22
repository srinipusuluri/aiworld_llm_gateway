"""CLI: python -m gateway.cli init-db [--seed] | seed | create-key | backup | restore |
verify-backup."""
from __future__ import annotations

import argparse
import asyncio
import sys

from . import providers as _providers  # noqa: F401  (import order: avoids a secrets<->providers cycle)
from .config import Settings
from .storage.factory import build_store
from .storage.seed import create_api_key, seed


async def _dr(args: argparse.Namespace, settings: Settings) -> int:
    """UC70 backup / restore / verify-backup (no gateway process needed)."""
    import json
    from datetime import UTC, datetime
    from pathlib import Path

    from .config import resolve_database_url
    from .ha import backup as bk
    from .storage.sql.db import make_engine

    url = getattr(args, "target_url", None) or resolve_database_url(settings)
    is_pg = url.startswith("postgres")
    try:
        if args.cmd == "backup":
            fmt = args.format
            if fmt == "auto":
                fmt = ("pgdump" if bk.pg_tools_available() else "archive") if is_pg else "sqlite"
            ext = {"sqlite": "sqlite", "archive": "zip", "pgdump": "dump"}[fmt]
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            out = args.out or str(Path(settings.backup_dir or "backups") / f"gateway-{ts}.{ext}")
            if fmt == "sqlite":
                res = bk.sqlite_backup(bk.sqlite_path(url), out)
            elif fmt == "pgdump":
                res = bk.pg_dump(url, out)
            else:
                engine = make_engine(url)
                try:
                    res = await bk.export_archive(engine, out)
                finally:
                    await engine.dispose()
                res = {"format": "archive", "path": out, "sha256": res["archive_sha256"],
                       "bytes": res["archive_bytes"],
                       "rows": {k: v["rows"] for k, v in res["tables"].items()}}
            print(json.dumps(res, indent=2))
            print("Backup contains hashed/encrypted secrets as stored; protect it like the DB.")
        elif args.cmd == "verify-backup":
            rep = await bk.verify_any(args.file)
            print(json.dumps(rep, indent=2, default=str))
            return 0 if rep["ok"] else 1
        elif args.cmd == "restore":
            fmt = bk.detect_format(args.file)
            if fmt == "sqlite":
                res = bk.sqlite_restore(args.file, bk.sqlite_path(url), force=args.force) \
                    if not is_pg else None
                if res is None:
                    print("error: a sqlite backup can only restore into a sqlite target; use "
                          "an archive/pgdump backup for Postgres", file=sys.stderr)
                    return 1
            elif fmt == "pgdump":
                res = bk.pg_restore(args.file, url, force=args.force)
            else:
                engine = make_engine(url)
                try:
                    res = await bk.import_archive(args.file, engine, force=args.force)
                finally:
                    await engine.dispose()
            print(json.dumps({"restored": res}, indent=2))
    except bk.BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


async def _run(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.cmd in ("backup", "restore", "verify-backup"):
        return await _dr(args, settings)
    store = build_store(settings)
    try:
        if args.cmd == "init-db":
            await store.init(create_schema=True)
            print("schema ready")
            if args.seed:
                print("seeded:", await seed(store, settings))
        elif args.cmd == "seed":
            await store.init(create_schema=True)
            print("seeded:", await seed(store, settings))
        elif args.cmd == "create-key":
            await store.init(create_schema=True)
            tenant = await store.tenants.get(args.tenant)
            if tenant is None:
                print(f"error: tenant '{args.tenant}' not found", file=sys.stderr)
                return 1
            if args.application and not await store.applications.get(args.application,
                                                                     args.tenant):
                print(f"error: application '{args.application}' not found in tenant",
                      file=sys.stderr)
                return 1
            rec, raw = await create_api_key(
                store, settings, tenant_id=args.tenant, application_id=args.application,
                name=args.name, roles=args.roles, expires_in_days=args.expires_in_days)
            print(f"id:     {rec.id}\nprefix: {rec.key_prefix}\nsecret: {raw}")
            print("Store the secret now; it cannot be shown again.")
    finally:
        await store.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gateway.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init-db", help="create schema")
    init.add_argument("--seed", action="store_true", help="also seed demo data")
    sub.add_parser("seed", help="idempotent seed")
    ck = sub.add_parser("create-key", help="create an API key")
    ck.add_argument("--tenant", required=True)
    ck.add_argument("--application")
    ck.add_argument("--name", default="cli-key")
    ck.add_argument("--roles", nargs="+", default=["app"])
    ck.add_argument("--expires-in-days", type=int)
    bkp = sub.add_parser("backup", help="back up the database (sqlite copy / pg_dump / archive)")
    bkp.add_argument("--out", help="output file (default BACKUP_DIR or ./backups/<ts>)")
    bkp.add_argument("--format", choices=["auto", "sqlite", "archive", "pgdump"],
                     default="auto")
    bkp.add_argument("--target-url", help="database URL (default: configured DATABASE_URL)")
    rst = sub.add_parser("restore", help="restore a backup into the target database")
    rst.add_argument("--from", dest="file", required=True)
    rst.add_argument("--target-url", help="database URL to restore INTO (default: configured)")
    rst.add_argument("--force", action="store_true", help="overwrite a non-empty target")
    vb = sub.add_parser("verify-backup", help="check integrity and restorability of a backup")
    vb.add_argument("file")
    return asyncio.run(_run(p.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
