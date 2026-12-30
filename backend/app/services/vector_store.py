"""Qdrant vector store adapter with sentence-transformers embedding.

Shared by SOP RAG, tenant knowledge RAG, and code AST RAG.
Keeps the same normalized result format the retrieval pipeline expects.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from threading import Lock
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_client_lock = Lock()
_client = None
_model_lock = Lock()
_models: dict[str, Any] = {}


def get_client():
    """Return a cached QdrantClient pointed at settings.qdrant_url."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            from qdrant_client import QdrantClient

            settings = get_settings()
            _client = QdrantClient(url=settings.qdrant_url, timeout=10)
    return _client


def get_embedding_model(model_name: str):
    """Return a cached SentenceTransformer model by name."""
    if model_name in _models:
        return _models[model_name]
    with _model_lock:
        if model_name not in _models:
            settings = get_settings()
            cache_dir = Path(settings.code_embedding_cache_dir)
            cache_dir.mkdir(parents=True, exist_ok=True)
            from sentence_transformers import SentenceTransformer

            _models[model_name] = SentenceTransformer(model_name, cache_folder=str(cache_dir))
    return _models[model_name]


def _to_uuid(raw_id: str) -> str:
    """Qdrant only accepts UUID or unsigned-int point IDs."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"realkeeper:{raw_id}"))


def ensure_collection(collection: str, dim: int) -> None:
    """Create the collection with cosine distance if it doesn't exist."""
    from qdrant_client.models import Distance, VectorParams

    client = get_client()
    if not client.collection_exists(collection):
        client.create_collection(
            collection,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )


def upsert_chunks(
    collection: str,
    ids: list[str],
    documents: list[str],
    metadatas: list[dict],
    model_name: str,
) -> int:
    """Embed and upsert document chunks; returns the number of points written."""
    from qdrant_client.models import PointStruct

    if not ids:
        return 0
    model = get_embedding_model(model_name)
    dim = model.get_sentence_embedding_dimension()
    ensure_collection(collection, dim)
    vectors = model.encode(documents, show_progress_bar=False).tolist()
    points = [
        PointStruct(id=_to_uuid(pid), vector=vec, payload={**meta, "chunk_id": pid, "text": doc})
        for pid, vec, meta, doc in zip(ids, vectors, metadatas, documents)
    ]
    get_client().upsert(collection, points=points, wait=True)
    return len(points)


def query_by_text(
    collection: str,
    query: str,
    top_k: int,
    model_name: str,
    must_conditions: list[dict] | None = None,
) -> list[dict]:
    """Search by query text; returns normalized results sorted by similarity desc.

    Output format: [{"chunk_id", "text", "score", "metadata"}]
    Score is Qdrant cosine similarity (higher = more relevant).
    """
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    model = get_embedding_model(model_name)
    vector = model.encode(query, show_progress_bar=False).tolist()
    qdrant_filter = None
    if must_conditions:
        qdrant_filter = Filter(
            must=[
                FieldCondition(key=c["key"], match=MatchValue(value=c["value"]))
                for c in must_conditions
            ]
        )
    result = get_client().query_points(
        collection,
        query=vector,
        limit=top_k,
        query_filter=qdrant_filter,
        with_payload=True,
    )
    return [
        {
            "chunk_id": (p.payload or {}).get("chunk_id", ""),
            "text": (p.payload or {}).get("text", ""),
            "score": float(p.score) if p.score is not None else 0.0,
            "metadata": {k: v for k, v in (p.payload or {}).items() if k not in ("chunk_id", "text")},
        }
        for p in result.points
    ]


def delete_by_filters(collection: str, must_conditions: list[dict]) -> int:
    """Delete points matching field conditions; returns the number deleted (best-effort)."""
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    qdrant_filter = Filter(
        must=[
            FieldCondition(key=c["key"], match=MatchValue(value=c["value"]))
            for c in must_conditions
        ]
    )
    try:
        result = get_client().count(collection, count_filter=qdrant_filter, exact=True)
        count = result.count
        if count == 0:
            return 0
        get_client().delete(collection, points_selector=qdrant_filter, wait=True)
        return count
    except Exception:
        return 0


def collection_count(collection: str) -> int:
    """Return the number of points in a collection; 0 if collection doesn't exist."""
    try:
        if not get_client().collection_exists(collection):
            return 0
        return get_client().count(collection, exact=True).count
    except Exception:
        return 0
