"""/v1/rag: tenant-scoped document collections and search (auto-included via routers/extras).

All routes resolve the tenant from the authenticated identity (never the body). A collection
owned by another tenant is indistinguishable from a missing one (404).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..authz import require
from ..contracts.identity import Identity
from ..contracts.policy import GuardrailPolicy
from ..core.ids import new_id
from ..integrations.rag import get_retriever, ingest_document
from ..storage.sql.rag_store import RagCollection, RagDocument
from .admin_common import conflict, log_action, not_found, store_of

router = APIRouter(prefix="/v1/rag", tags=["rag"])

RagManager = Annotated[Identity, Depends(require("rag:manage"))]
RagReader = Annotated[Identity, Depends(require("rag:read"))]


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    description: str | None = Field(None, max_length=1000)


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    text: str = Field(min_length=1, max_length=500_000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentOut(RagDocument):
    pii_redactions: dict[str, int] = Field(default_factory=dict)


class SearchIn(BaseModel):
    collection: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=10_000)
    top_k: int = Field(4, ge=1, le=20)
    retriever: Literal["bm25", "embedding"] = "bm25"


class SearchHit(BaseModel):
    id: str  # document id
    chunk: int
    title: str
    text: str
    score: float


class SearchOut(BaseModel):
    collection: str
    data: list[SearchHit]


async def _collection(request: Request, identity: Identity, ref: str) -> RagCollection:
    col = await store_of(request).rag.get_collection(identity.effective_tenant_id, ref)
    if col is None:
        raise not_found("RAG collection")
    return col


@router.post("/collections", response_model=RagCollection, status_code=201)
async def create_collection(body: CollectionIn, request: Request, identity: RagManager):
    tid = identity.effective_tenant_id
    rag = store_of(request).rag
    if await rag.get_collection(tid, body.name) is not None:
        raise conflict("RAG collection")
    col = RagCollection(id=new_id("col"), tenant_id=tid, name=body.name,
                        description=body.description, created_at=datetime.now(UTC))
    await rag.create_collection(col)
    await log_action(request, identity, "rag:manage", f"rag_collection:{col.id}")
    return col


@router.get("/collections")
async def list_collections(request: Request, identity: RagReader):
    cols = await store_of(request).rag.list_collections(identity.effective_tenant_id)
    return {"object": "list", "data": [c.model_dump(mode="json") for c in cols]}


@router.delete("/collections/{collection_id}")
async def delete_collection(collection_id: str, request: Request, identity: RagManager):
    col = await _collection(request, identity, collection_id)
    await store_of(request).rag.delete_collection(identity.effective_tenant_id, col.id)
    await log_action(request, identity, "rag:manage", f"rag_collection:{col.id}")
    return {"id": col.id, "deleted": True}


@router.post("/collections/{collection_id}/documents", response_model=DocumentOut,
             status_code=201)
async def add_document(collection_id: str, body: DocumentIn, request: Request,
                       identity: RagManager):
    """Ingest text. PII is redacted per the tenant GuardrailPolicy BEFORE storage
    (pii_mode 'off' stores verbatim); `pii_redactions` reports what was replaced."""
    col = await _collection(request, identity, collection_id)
    tid = identity.effective_tenant_id
    store = store_of(request)
    guard = await store.guardrails.get(tid) or GuardrailPolicy(tenant_id=tid)
    from ..limits import get_enforcer  # F5: max_rag_ingest_docs = documents per collection
    n_docs = len(await store.rag.list_documents(tid, col.id))
    await get_enforcer(request.app.state).enforce_bulk(identity, "rag_ingest", n_docs + 1)
    doc, counts = await ingest_document(store, tid, col.id, title=body.title, text=body.text,
                                        metadata=body.metadata, guard=guard)
    await log_action(request, identity, "rag:manage", f"rag_document:{doc.id}")
    return DocumentOut(**doc.model_dump(), pii_redactions=counts)


@router.get("/collections/{collection_id}/documents")
async def list_documents(collection_id: str, request: Request, identity: RagReader):
    col = await _collection(request, identity, collection_id)
    docs = await store_of(request).rag.list_documents(identity.effective_tenant_id, col.id)
    return {"object": "list", "collection": col.id,
            "data": [d.model_dump(mode="json") for d in docs]}


@router.delete("/collections/{collection_id}/documents/{doc_id}")
async def delete_document(collection_id: str, doc_id: str, request: Request,
                          identity: RagManager):
    col = await _collection(request, identity, collection_id)
    ok = await store_of(request).rag.delete_document(identity.effective_tenant_id, col.id,
                                                     doc_id)
    if not ok:
        raise not_found("RAG document")
    return {"id": doc_id, "deleted": True}


@router.post("/search", response_model=SearchOut)
async def search(body: SearchIn, request: Request, identity: RagReader):
    col = await _collection(request, identity, body.collection)
    tid = identity.effective_tenant_id
    chunks = await store_of(request).rag.chunks(tid, col.id)
    hits = await get_retriever(body.retriever).retrieve(body.query, chunks, body.top_k)
    return SearchOut(collection=col.id, data=[
        SearchHit(id=h.chunk.document_id, chunk=h.chunk.ord, title=h.chunk.title,
                  text=h.chunk.text, score=h.score) for h in hits])

