"""RAG tables + repository (collections, documents, chunks). Every query is tenant-scoped.

Tables share the gateway SQLAlchemy `metadata`, so `SqlStore.init()` (create_all) creates them
on fresh and existing databases alike.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from . import tables as t

_S = sa.String

rag_collections = sa.Table(
    "rag_collections", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "name", name="uq_rag_collection_name"),
)

rag_documents = sa.Table(
    "rag_documents", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("collection_id", _S(128), nullable=False, index=True),
    sa.Column("title", _S(512), nullable=False),
    sa.Column("metadata", sa.JSON, nullable=False, default=dict),
    sa.Column("chunk_count", sa.Integer, nullable=False, default=0),
    sa.Column("char_count", sa.Integer, nullable=False, default=0),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
)

rag_chunks = sa.Table(
    "rag_chunks", t.metadata,
    sa.Column("id", _S(160), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("collection_id", _S(128), nullable=False, index=True),
    sa.Column("document_id", _S(128), nullable=False, index=True),
    sa.Column("title", _S(512), nullable=False, default=""),
    sa.Column("ord", sa.Integer, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
)


class RagCollection(BaseModel):
    id: str
    tenant_id: str
    name: str
    description: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    document_count: int = 0


class RagDocument(BaseModel):
    id: str
    tenant_id: str
    collection_id: str
    title: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    chunk_count: int = 0
    char_count: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RagChunk(BaseModel):
    id: str
    tenant_id: str
    collection_id: str
    document_id: str
    title: str = ""
    ord: int = 0
    text: str


class SqlRagRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def _all(self, stmt) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(stmt)).mappings().all())

    # ---- collections
    async def create_collection(self, c: RagCollection) -> RagCollection:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(rag_collections).values(
                id=c.id, tenant_id=c.tenant_id, name=c.name, description=c.description,
                created_at=c.created_at))
        return c

    async def get_collection(self, tenant_id: str, ref: str) -> RagCollection | None:
        """Resolve by id or name, strictly within `tenant_id`."""
        c = rag_collections.c
        rows = await self._all(sa.select(rag_collections).where(
            c.tenant_id == tenant_id, sa.or_(c.id == ref, c.name == ref)))
        if not rows:
            return None
        row = next((r for r in rows if r["id"] == ref), rows[0])
        return await self._with_count(row)

    async def _with_count(self, row) -> RagCollection:
        n = (await self._all(sa.select(sa.func.count().label("n")).select_from(rag_documents).where(
            rag_documents.c.tenant_id == row["tenant_id"],
            rag_documents.c.collection_id == row["id"])))[0]["n"]
        return RagCollection(id=row["id"], tenant_id=row["tenant_id"], name=row["name"],
                             description=row["description"], created_at=row["created_at"],
                             document_count=int(n))

    async def list_collections(self, tenant_id: str) -> list[RagCollection]:
        rows = await self._all(sa.select(rag_collections).where(
            rag_collections.c.tenant_id == tenant_id).order_by(
                rag_collections.c.created_at, rag_collections.c.id))
        return [await self._with_count(r) for r in rows]

    async def delete_collection(self, tenant_id: str, collection_id: str) -> bool:
        async with self.engine.begin() as conn:
            for tbl in (rag_chunks, rag_documents):
                await conn.execute(sa.delete(tbl).where(
                    tbl.c.tenant_id == tenant_id, tbl.c.collection_id == collection_id))
            res = await conn.execute(sa.delete(rag_collections).where(
                rag_collections.c.tenant_id == tenant_id,
                rag_collections.c.id == collection_id))
            return res.rowcount > 0

    # ---- documents
    async def add_document(self, doc: RagDocument, chunks: list[RagChunk]) -> RagDocument:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(rag_documents).values(
                id=doc.id, tenant_id=doc.tenant_id, collection_id=doc.collection_id,
                title=doc.title, metadata=doc.metadata, chunk_count=doc.chunk_count,
                char_count=doc.char_count, created_at=doc.created_at))
            if chunks:
                await conn.execute(sa.insert(rag_chunks), [
                    {"id": c.id, "tenant_id": c.tenant_id, "collection_id": c.collection_id,
                     "document_id": c.document_id, "title": c.title, "ord": c.ord,
                     "text": c.text} for c in chunks])
        return doc

    @staticmethod
    def _doc(r) -> RagDocument:
        return RagDocument(id=r["id"], tenant_id=r["tenant_id"], collection_id=r["collection_id"],
                           title=r["title"], metadata=r["metadata"] or {},
                           chunk_count=r["chunk_count"], char_count=r["char_count"],
                           created_at=r["created_at"])

    async def list_documents(self, tenant_id: str, collection_id: str) -> list[RagDocument]:
        c = rag_documents.c
        rows = await self._all(sa.select(rag_documents).where(
            c.tenant_id == tenant_id, c.collection_id == collection_id).order_by(
                c.created_at, c.id))
        return [self._doc(r) for r in rows]

    async def delete_document(self, tenant_id: str, collection_id: str, doc_id: str) -> bool:
        async with self.engine.begin() as conn:
            await conn.execute(sa.delete(rag_chunks).where(
                rag_chunks.c.tenant_id == tenant_id,
                rag_chunks.c.collection_id == collection_id,
                rag_chunks.c.document_id == doc_id))
            res = await conn.execute(sa.delete(rag_documents).where(
                rag_documents.c.tenant_id == tenant_id,
                rag_documents.c.collection_id == collection_id,
                rag_documents.c.id == doc_id))
            return res.rowcount > 0

    async def chunks(self, tenant_id: str, collection_id: str) -> list[RagChunk]:
        c = rag_chunks.c
        rows = await self._all(sa.select(rag_chunks).where(
            c.tenant_id == tenant_id, c.collection_id == collection_id).order_by(
                c.document_id, c.ord))
        return [RagChunk(**{k: r[k] for k in RagChunk.model_fields}) for r in rows]
