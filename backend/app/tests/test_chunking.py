"""Tests for structure-aware recursive token chunking."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import chunking  # noqa: E402
from app.services.rag_service import _build_rerank_pairs  # noqa: E402


class CharTokenizer:
    """Deterministic one-character token model for offline assertions."""

    def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
        return [ord(char) for char in text]

    def decode(self, ids: list[int], skip_special_tokens: bool = True) -> str:
        return "".join(chr(value) for value in ids)


def test_short_markdown_sop_is_one_semantic_chunk():
    text = "# 雨天外卖运营 SOP\n\n## 关键动作\n\n检查骑手运力。\n补充门店备货。"
    chunks = chunking.chunk_markdown(
        text,
        title="雨天外卖运营 SOP",
        model_name="test-model",
        tokenizer=CharTokenizer(),
    )
    assert len(chunks) == 1
    assert chunks[0]["content"].startswith("# 雨天外卖运营 SOP")
    assert "## 关键动作" in chunks[0]["content"]
    assert chunks[0]["heading_path"] == "雨天外卖运营 SOP"
    assert chunks[0]["token_count"] <= chunking.EMBEDDING_CHUNK_MAX_TOKENS


def test_long_markdown_section_is_recursively_split_by_tokens():
    body = "".join(f"第{i}步检查骑手运力和门店出餐速度。" for i in range(50))
    text = f"# 门店 SOP\n\n## 长流程\n\n{body}"
    chunks = chunking.chunk_markdown(
        text,
        title="门店 SOP",
        max_tokens=100,
        overlap_tokens=12,
        model_name="test-model",
        tokenizer=CharTokenizer(),
    )
    assert len(chunks) > 1
    assert all(chunk["token_count"] <= 100 for chunk in chunks)
    assert all("门店 SOP > 长流程" in chunk["content"] for chunk in chunks)


def test_plain_text_without_boundaries_is_hard_split_by_tokens():
    text = "运" * 300
    chunks = chunking.chunk_plain_text(
        text,
        heading_path=["门店手册.txt"],
        max_tokens=80,
        overlap_tokens=8,
        model_name="test-model",
        tokenizer=CharTokenizer(),
    )
    assert len(chunks) > 1
    assert all(chunk["token_count"] <= 80 for chunk in chunks)
    assert all(chunk["content"].startswith("门店手册.txt") for chunk in chunks)


def test_large_ast_code_chunk_preserves_symbol_header():
    header = "file: service.py\nlanguage: python\ntype: function\nsymbol: run\nsignature: run\ncode:"
    body = "value = " + " + ".join(str(i) for i in range(500))
    chunk = {"content": f"{header}\n{body}", "metadata": {"symbol_name": "run"}}
    pieces = chunking.split_oversized_code_chunk(
        chunk,
        max_tokens=120,
        overlap_tokens=12,
        model_name="test-model",
        tokenizer=CharTokenizer(),
    )
    assert len(pieces) > 1
    assert all(len(piece["content"]) <= 120 for piece in pieces)
    assert all("symbol: run" in piece["content"] for piece in pieces)
    assert all(piece["metadata"]["is_partial"] is True for piece in pieces)
    assert pieces[-1]["metadata"]["part_count"] == len(pieces)


def test_rerank_pairs_are_bounded_without_character_truncation(monkeypatch):
    import app.services.rag_service as rag

    monkeypatch.setattr(rag, "truncate_by_tokens", lambda text, limit, model_name=None: text[:limit])
    monkeypatch.setattr(rag, "count_tokens", lambda text, model_name=None: len(text))
    docs = [{"snippet": "文档" * 600}, {"snippet": "短片段"}]
    pairs = _build_rerank_pairs("问题" * 100, docs)
    assert (len(pairs[0][0]), len(pairs[0][1])) == (rag.RERANK_QUERY_MAX_TOKENS, 384), (
        len(pairs[0][0]),
        len(pairs[0][1]),
    )
    assert all(len(pair[0]) <= rag.RERANK_QUERY_MAX_TOKENS for pair in pairs)
    assert pairs[0][1] == "文档" * 192
    assert pairs[1][1] == "短片段"
