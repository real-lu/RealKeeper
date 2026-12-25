"""RAG service for local Markdown SOP knowledge.

The service prefers ChromaDB when available and keeps a simple keyword fallback so the
open-source demo still works without embeddings or network access.

Query results are cached via Redis (with in-memory fallback) with a 5-min TTL
to reduce redundant vector searches.
"""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from app.core.redis_client import redis_client
from pathlib import Path
from typing import Iterable
from app.core.config import get_settings

ROOT_DIR = Path(__file__).resolve().parents[3]
KNOWLEDGE_DIR = ROOT_DIR / "docs" / "knowledge"

_COLLECTION_NAME = "realkeeper_knowledge_v2"

_reranker = None
_reranker_checked = False


def _get_ef():
    try:
        if not get_settings().rag_vector_enabled:
            return None
        import os
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
        from chromadb.utils import embedding_functions
        return embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="BAAI/bge-small-zh-v1.5",
        )
    except Exception:
        return None


def _read_markdown_files() -> list[dict]:
    docs = []
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        content = path.read_text(encoding="utf-8")
        title = next((line.lstrip("# ").strip() for line in content.splitlines() if line.startswith("#")), path.stem)
        docs.append({
            "title": title,
            "source": str(path.relative_to(ROOT_DIR)).replace("\\", "/"),
            "category": path.stem,
            "tags": path.stem.replace("_", ","),
            "content": content,
        })
    return docs


def _chunk_text(text: str, chunk_size: int = 900, overlap: int = 120) -> Iterable[str]:
    normalized = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(normalized) <= chunk_size:
        yield normalized
        return
    start = 0
    while start < len(normalized):
        end = min(start + chunk_size, len(normalized))
        yield normalized[start:end]
        if end == len(normalized):
            break
        start = max(0, end - overlap)


def ingest_documents() -> dict:
    """Ingest Markdown knowledge into ChromaDB when available."""

    settings = get_settings()
    if not settings.rag_vector_enabled:
        return {"success": False, "documents": 0, "chunks": 0, "backend": "keyword",
                "error": "vector RAG disabled (RAG_VECTOR_ENABLED=false)"}
    docs = _read_markdown_files()
    chunks = []
    metadatas = []
    ids = []

    for doc in docs:
        for idx, chunk in enumerate(_chunk_text(doc["content"])):
            ids.append(f"{Path(doc['source']).stem}-{idx}")
            chunks.append(chunk)
            metadatas.append({
                "title": doc["title"],
                "source": doc["source"],
                "category": doc["category"],
                "tags": doc["tags"],
                "scope": "public",
                "tenant_id": "public",
            })

    try:
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        client = chromadb.PersistentClient(
            path=settings.chroma_dir, settings=ChromaSettings(anonymized_telemetry=False)
        )
        collection = client.get_or_create_collection(
            _COLLECTION_NAME, embedding_function=_get_ef()
        )
        if ids:
            existing = collection.get(ids=ids)
            existing_ids = set(existing.get("ids", []))
            new_items = [(i, c, m) for i, c, m in zip(ids, chunks, metadatas) if i not in existing_ids]
            if new_items:
                collection.add(
                    ids=[item[0] for item in new_items],
                    documents=[item[1] for item in new_items],
                    metadatas=[item[2] for item in new_items],
                )
        return {"success": True, "documents": len(docs), "chunks": len(chunks), "backend": "chromadb"}
    except Exception as exc:
        return {"success": False, "documents": len(docs), "chunks": len(chunks), "backend": "keyword", "error": str(exc)}


def _keyword_query(query: str, top_k: int) -> list[dict]:
    tokens = [token.lower() for token in re.findall(r"[\w\u4e00-\u9fff]+", query) if token.strip()]
    scored = []
    for doc in _read_markdown_files():
        haystack = f"{doc['title']} {doc['tags']} {doc['content']}".lower()
        score = sum(haystack.count(token) for token in tokens)
        if score > 0:
            scored.append((score, doc))
    if not scored:
        scored = [(1, doc) for doc in _read_markdown_files()]
    scored.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "title": doc["title"],
            "snippet": doc["content"][:500],
            "score": float(score),
            "source": doc["source"],
            "category": doc["category"],
            "tags": doc["tags"],
            "type": "public",
            "metadata": {"scope": "public", "tenant_id": "public"},
        }
        for score, doc in scored[:top_k]
    ]


def _get_reranker():
    """Lazy-load the CrossEncoder reranker; return None to degrade to plain RRF.

    Kept lazy so torch never enters the process when rerank is disabled
    (tests/CI set RAG_RERANK_ENABLED=false alongside RAG_VECTOR_ENABLED=false).
    """

    global _reranker, _reranker_checked
    if _reranker_checked:
        return _reranker
    _reranker_checked = True
    try:
        settings = get_settings()
        if not settings.rag_rerank_enabled:
            return None
        from sentence_transformers import CrossEncoder
        _reranker = CrossEncoder(settings.rag_rerank_model, max_length=512)
    except Exception:
        _reranker = None
    return _reranker


def _vector_query(query: str, top_k: int, collection: str) -> list[dict]:
    """Vector-channel recall via ChromaDB; raises on failure (caller degrades)."""

    import chromadb
    from chromadb.config import Settings as ChromaSettings

    settings = get_settings()
    client = chromadb.PersistentClient(
        path=settings.chroma_dir, settings=ChromaSettings(anonymized_telemetry=False)
    )
    coll = client.get_or_create_collection(collection, embedding_function=_get_ef())
    if coll.count() == 0:
        if collection in ("realkeeper_knowledge", _COLLECTION_NAME):
            ingest_documents()
        else:
            return []
    result = coll.query(query_texts=[query], n_results=top_k)
    docs = result.get("documents", [[]])[0]
    metas = result.get("metadatas", [[]])[0]
    distances = result.get("distances", [[]])[0]
    return [
        {
            "title": meta.get("title", "Untitled"),
            "snippet": doc[:500],
            "score": float(1 / (1 + distance)) if distance is not None else 0.0,
            "source": meta.get("source", ""),
            "category": meta.get("category", ""),
            "tags": meta.get("tags", ""),
            "type": meta.get("scope", "public"),
            "metadata": meta,
        }
        for doc, meta, distance in zip(docs, metas, distances)
    ]


def _parallel_recall(query: str, top_k: int, collection: str) -> list[list[dict]]:
    """Run vector + keyword channels concurrently; failed channels degrade to []."""

    def _vector() -> list[dict]:
        try:
            docs = _vector_query(query, top_k, collection)
        except Exception:
            docs = []
        for d in docs:
            d["channel"] = "vector"
        return docs

    def _keyword() -> list[dict]:
        docs = _keyword_query(query, top_k)
        for d in docs:
            d["channel"] = "keyword"
        return docs

    channels: list[list[dict]] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_vector), pool.submit(_keyword)]
        for future in futures:
            try:
                channels.append(future.result(timeout=20))
            except Exception:
                channels.append([])
    return channels


def _rrf_fuse(channels: list[list[dict]], k: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion across recall channels.

    score(doc) = sum over channels of 1 / (k + rank). Vector-channel results
    are chunk-level, so entries merge by source+title; the best-ranked
    snippet wins.
    """

    fused: dict[str, dict] = {}
    for results in channels:
        for rank, doc in enumerate(results, start=1):
            key = f"{doc.get('source', '')}|{doc.get('title', '')}"
            if key not in fused:
                entry = dict(doc)
                entry["rrf_score"] = 0.0
                entry["channels"] = []
                fused[key] = entry
            fused[key]["rrf_score"] += 1.0 / (k + rank)
            channel = doc.get("channel", "")
            if channel and channel not in fused[key]["channels"]:
                fused[key]["channels"].append(channel)
    return sorted(fused.values(), key=lambda d: d["rrf_score"], reverse=True)


def _rerank(query: str, docs: list[dict], top_k: int) -> list[dict]:
    """Cross-encoder rerank; silently degrades to RRF order on failure."""

    reranker = _get_reranker()
    if reranker is None or not docs:
        for d in docs:
            d["reranked"] = False
        return docs[:top_k]
    try:
        pairs = [[query, d.get("snippet", "")[:512]] for d in docs]
        scores = reranker.predict(pairs, show_progress_bar=False)
        for d, s in zip(docs, scores):
            d["rerank_score"] = float(s)
            d["reranked"] = True
        docs.sort(key=lambda x: x["rerank_score"], reverse=True)
    except Exception:
        for d in docs:
            d["reranked"] = False
    return docs[:top_k]


def query_knowledge(query: str, top_k: int = 4, collection: str = None) -> list[dict]:
    """Dual-channel recall -> RRF fusion -> cross-encoder rerank.

    Pipeline: parallel vector + keyword recall -> Reciprocal Rank Fusion ->
    CrossEncoder rerank -> top_k. Failed stages degrade gracefully:
    vector down -> keyword only; reranker down -> plain RRF order.
    Results are cached with a 5-min TTL to reduce redundant queries.
    Supports skill-specific collections via the ``collection`` parameter.
    """

    if collection is None:
        collection = _COLLECTION_NAME

    cache_key = f"rag:{collection}:{hashlib.md5(f'{query}|{top_k}'.encode()).hexdigest()}"
    cached = redis_client.get_json(cache_key)
    if cached is not None:
        return cached

    settings = get_settings()
    if not settings.rag_vector_enabled:
        # Disabled mode (tests/CI): single keyword channel, no torch import.
        results = _keyword_query(query, top_k)
        redis_client.set_json(cache_key, results, ttl=300)
        return results

    recall_size = max(settings.rag_recall_per_channel, top_k)
    channels = _parallel_recall(query, recall_size, collection)
    fused = _rrf_fuse(channels)
    results = _rerank(query, fused, top_k)
    if not results:
        results = _keyword_query(query, top_k)
    redis_client.set_json(cache_key, results, ttl=300)
    return results
