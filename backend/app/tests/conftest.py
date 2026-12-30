"""Shared pytest configuration.

Vector RAG is disabled in tests: loading torch and the vector client in the same
test process can abort on some platforms (macOS ARM), and keyword
fallback already covers the assertions tests make. Set
``RAG_VECTOR_ENABLED=true`` to opt back in.

Tests run against a dedicated SQLite file so they never pollute the demo
database (realkeeper.db) with API-test records. Set ``DATABASE_URL`` to
override. Seeding is disabled — tests create their own fixtures.
"""

import os

os.environ.setdefault("RAG_VECTOR_ENABLED", "false")
os.environ.setdefault("RAG_RERANK_ENABLED", "false")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_realkeeper.db")
os.environ.setdefault("SEED_DEMO_ON_STARTUP", "false")
