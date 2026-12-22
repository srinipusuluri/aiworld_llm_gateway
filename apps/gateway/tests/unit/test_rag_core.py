from __future__ import annotations

from gateway.integrations.rag import (
    BM25Retriever,
    EmbeddingRetriever,
    Hit,
    build_context_block,
    chunk_text,
    tokenize,
)
from gateway.storage.sql.rag_store import RagChunk


def _chunks(texts: dict[str, str]) -> list[RagChunk]:
    return [RagChunk(id=f"{k}#0", tenant_id="t", collection_id="c", document_id=k, title=k,
                     ord=0, text=v) for k, v in texts.items()]


def test_chunk_small_text_single_chunk():
    assert chunk_text("hello world") == ["hello world"]
    assert chunk_text("   ") == []


def test_chunk_paragraph_packing_and_overlap():
    paras = [f"Paragraph {i} " + "word " * 30 for i in range(6)]
    out = chunk_text("\n\n".join(paras), max_chars=400, overlap=50)
    assert len(out) > 1
    # overlap: each later chunk starts with the tail of the previous chunk's content
    assert all(len(c) <= 400 + 60 for c in out)
    assert out[1].split("\n\n")[0] in out[0]


def test_chunk_long_paragraph_is_split():
    long = "Sentence number one is here. " * 100
    out = chunk_text(long, max_chars=300, overlap=0)
    assert len(out) > 5 and all(len(c) <= 300 for c in out)
    assert chunk_text("x" * 1000, max_chars=300, overlap=0)[0] == "x" * 300


def test_tokenize_stems_and_drops_stopwords():
    assert tokenize("The refunds are being processed") == ["refund", "process"]


async def test_bm25_ranking_sanity():
    chunks = _chunks({
        "refund": "Customers may request a refund within 30 days of purchase.",
        "sla": "Uptime guarantee is 99.9 percent monthly.",
        "api": "API rate limit is 600 requests per minute.",
    })
    r = BM25Retriever()
    hits = await r.retrieve("how do I get a refund", chunks, 3)
    assert hits[0].chunk.document_id == "refund" and hits[0].score > 0
    assert [h.chunk.document_id for h in await r.retrieve("rate limit requests", chunks, 1)] \
        == ["api"]
    assert await r.retrieve("zebra unicorn", chunks, 3) == []
    assert await r.retrieve("", chunks, 3) == []


async def test_embedding_retriever_pluggable():
    chunks = _chunks({"a": "refund policy for customers", "b": "uptime sla credits"})
    hits = await EmbeddingRetriever().retrieve("refund customers", chunks, 2)
    assert hits and hits[0].chunk.document_id == "a"
    custom = EmbeddingRetriever(lambda t: [1.0, 0.0] if "uptime" in t else [0.0, 1.0])
    hits = await custom.retrieve("uptime", chunks, 1)
    assert hits[0].chunk.document_id == "b"


def test_context_block_numbers_and_neutralizes_placeholders():
    c = _chunks({"d1": "Contact [EMAIL_1] for help."})
    text, digest = build_context_block([Hit(c[0], 1.0)], "cite")
    assert "[1] d1" in text and "Cite the sources" in text and "Use only the following" in text
    assert "[EMAIL_1]" not in text  # zero-width space breaks literal placeholders
    assert len(digest) == 16
