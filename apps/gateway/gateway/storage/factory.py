"""Build the Store and KV from Settings. No connections are made here."""
from __future__ import annotations

import httpx

from ..config import Settings, resolve_database_url
from .kv import KVStore, MemoryKV, UpstashKV
from .sql.db import make_engine
from .sql.store import SqlStore


def build_kv(settings: Settings, http: httpx.AsyncClient | None = None) -> KVStore:
    if settings.upstash_url and settings.upstash_token:
        return UpstashKV(settings.upstash_url, settings.upstash_token, http=http)
    return MemoryKV()


def build_store(settings: Settings, kv: KVStore | None = None) -> SqlStore:
    engine = make_engine(resolve_database_url(settings))
    store = SqlStore(engine, kv if kv is not None else build_kv(settings))
    if settings.database_replica_url:
        attach_replica(store, settings.database_replica_url, settings.replica_retry_s)
    return store


def attach_replica(store: SqlStore, url: str, retry_s: float = 15.0) -> None:
    """UC69: route read-heavy admin/analytics queries (log list, usage summary, audit list)
    to a read replica, falling back to the primary on any replica error."""
    from ..ha.failover import ReadReplicaRepo, ReplicaState
    from .sql.store import SqlAuditRepo, SqlRequestLogRepo

    engine = make_engine(url)
    state = ReplicaState(retry_s=retry_s)
    store.replica_engine = engine
    store.replica_state = state
    store.logs = ReadReplicaRepo(store.logs, SqlRequestLogRepo(engine), state,
                                 frozenset({"list", "usage_summary"}))
    store.audit = ReadReplicaRepo(store.audit, SqlAuditRepo(engine), state,
                                  frozenset({"list"}))
