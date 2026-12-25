"""Shared pytest configuration.

Vector RAG is disabled in tests: loading torch in the same process as
chromadb/onnxruntime aborts on some platforms (macOS ARM), and keyword
fallback already covers the assertions tests make. Set
``RAG_VECTOR_ENABLED=true`` to opt back in.
"""

import os

os.environ.setdefault("RAG_VECTOR_ENABLED", "false")
os.environ.setdefault("RAG_RERANK_ENABLED", "false")
