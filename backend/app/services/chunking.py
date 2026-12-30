"""Structure-aware recursive token chunking shared by all RAG sources.

The main rule is simple: structure selects semantic boundaries, tokens enforce
the model budget, and overlap preserves context across adjacent chunks.
"""

from __future__ import annotations

import re
from pathlib import Path
import os
from typing import Any

from app.core.config import get_settings

EMBEDDING_CHUNK_MAX_TOKENS = 448
EMBEDDING_CHUNK_OVERLAP_TOKENS = 64
RERANK_PAIR_MAX_TOKENS = 512
RERANK_QUERY_MAX_TOKENS = 96
RERANK_SPECIAL_TOKEN_RESERVE = 8

_tokenizers: dict[str, Any] = {}


def _get_tokenizer(model_name: str):
    """Return a cached Rust tokenizer for exact token accounting."""

    if model_name in _tokenizers:
        return _tokenizers[model_name]
    from tokenizers import Tokenizer

    local_file = _cached_tokenizer_file(model_name)
    tokenizer = Tokenizer.from_file(str(local_file)) if local_file else Tokenizer.from_pretrained(model_name)
    _tokenizers[model_name] = tokenizer
    return tokenizer


def _cached_tokenizer_file(model_name: str) -> Path | None:
    """Resolve a cached tokenizer without forcing a Hugging Face HEAD request."""

    cache_dirs = [
        Path(get_settings().code_embedding_cache_dir),
        Path(os.getenv("HF_HUB_CACHE", "")),
        Path.home() / ".cache" / "huggingface" / "hub",
    ]
    repo_dir_name = "models--" + model_name.replace("/", "--")
    for cache_dir in cache_dirs:
        if not cache_dir:
            continue
        repo_dir = cache_dir / repo_dir_name
        ref_file = repo_dir / "refs" / "main"
        if not ref_file.exists():
            continue
        snapshot_dir = repo_dir / "snapshots" / ref_file.read_text(encoding="utf-8").strip()
        tokenizer_file = snapshot_dir / "tokenizer.json"
        if tokenizer_file.exists():
            return tokenizer_file
    return None


def _encode(text: str, model_name: str | None, tokenizer: Any | None) -> list[int]:
    """Encode without special tokens used by embedding or cross-encoder heads."""

    active_tokenizer = tokenizer or _get_tokenizer(model_name or "")
    encoded = active_tokenizer.encode(str(text), add_special_tokens=False)
    return encoded.ids if hasattr(encoded, "ids") else encoded


def _decode(ids: list[int], model_name: str | None, tokenizer: Any | None) -> str:
    active_tokenizer = tokenizer or _get_tokenizer(model_name or "")
    return active_tokenizer.decode(ids, skip_special_tokens=True).strip()


def count_tokens(
    text: str,
    *,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> int:
    """Count model tokens; empty text is zero so callers can skip chunks."""

    if not text:
        return 0
    try:
        return len(_encode(text, model_name, tokenizer))
    except Exception:
        # Conservative fallback keeps ingestion usable when tokenizer files are
        # temporarily unavailable. Chinese is close to one token per character.
        return max(1, int(len(text) * 0.9))


def truncate_by_tokens(
    text: str,
    max_tokens: int,
    *,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> str:
    """Truncate text to at most max_tokens without using character counts."""

    if max_tokens <= 0 or not text:
        return ""
    try:
        ids = _encode(text, model_name, tokenizer)
        return text if len(ids) <= max_tokens else _decode(ids[:max_tokens], model_name, tokenizer)
    except Exception:
        # This fallback is only used when no tokenizer is available.
        limit = max(1, int(max_tokens / 0.9))
        return text[:limit].rstrip()


def _split_with_separator(text: str, separator: str) -> list[str]:
    if not separator:
        return [text]
    if separator.startswith("(?<="):
        return [part for part in re.split(separator, text) if part]
    return [part for part in re.split(f"({re.escape(separator)})", text) if part]


def _atomic_pieces(
    text: str,
    max_tokens: int,
    *,
    model_name: str | None,
    tokenizer: Any | None,
) -> list[str]:
    """Split text into pieces below max_tokens, preferring semantic boundaries."""

    if count_tokens(text, model_name=model_name, tokenizer=tokenizer) <= max_tokens:
        return [text] if text else []

    separators = [
        "\n\n",
        "\n",
        r"(?<=[。！？!?；;])\s*",
        r"(?<=[.])\s+",
        " ",
    ]
    for index, separator in enumerate(separators):
        pieces = _split_with_separator(text, separator)
        if len(pieces) <= 1:
            continue
        result: list[str] = []
        for piece in pieces:
            if count_tokens(piece, model_name=model_name, tokenizer=tokenizer) <= max_tokens:
                result.append(piece)
            else:
                result.extend(_atomic_pieces(
                    piece,
                    max_tokens,
                    model_name=model_name,
                    tokenizer=tokenizer,
                ))
        # A separator-only recursion can still produce the original text.
        if len(result) > 1 or (result and result[0] != text):
            return result

    ids = _encode(text, model_name, tokenizer)
    return [
        _decode(ids[start:start + max_tokens], model_name, tokenizer)
        for start in range(0, len(ids), max_tokens)
        if ids[start:start + max_tokens]
    ]


def _pack_pieces(
    pieces: list[str],
    max_tokens: int,
    *,
    model_name: str | None,
    tokenizer: Any | None,
) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0

    for piece in pieces:
        piece_tokens = count_tokens(piece, model_name=model_name, tokenizer=tokenizer)
        if piece_tokens > max_tokens:
            raise ValueError("piece exceeds the packing budget")
        if current and current_tokens + piece_tokens > max_tokens:
            chunks.append("".join(current).strip())
            current = []
            current_tokens = 0
        current.append(piece)
        current_tokens += piece_tokens

    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def _tail_tokens(
    text: str,
    max_tokens: int,
    *,
    model_name: str | None,
    tokenizer: Any | None,
) -> str:
    if max_tokens <= 0:
        return ""
    try:
        ids = _encode(text, model_name, tokenizer)
        return _decode(ids[-max_tokens:], model_name, tokenizer)
    except Exception:
        return text[-max_tokens:]


def recursive_token_split(
    text: str,
    *,
    max_tokens: int = EMBEDDING_CHUNK_MAX_TOKENS,
    overlap_tokens: int = EMBEDDING_CHUNK_OVERLAP_TOKENS,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> list[str]:
    """Recursively split oversized text by semantic boundaries, then add overlap."""

    text = text.strip()
    if not text:
        return []
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")

    if count_tokens(text, model_name=model_name, tokenizer=tokenizer) <= max_tokens:
        return [text]

    safe_overlap = max(0, min(overlap_tokens, max_tokens - 8))
    packing_max = max(1, max_tokens - safe_overlap - 1)
    pieces = _atomic_pieces(text, packing_max, model_name=model_name, tokenizer=tokenizer)
    chunks = _pack_pieces(pieces, packing_max, model_name=model_name, tokenizer=tokenizer)

    if safe_overlap and len(chunks) > 1:
        overlapped: list[str] = []
        for index, chunk in enumerate(chunks):
            if index == 0:
                overlapped.append(chunk)
                continue
            tail = _tail_tokens(chunks[index - 1], safe_overlap, model_name=model_name, tokenizer=tokenizer)
            candidate = f"{tail}\n{chunk}" if tail else chunk
            while count_tokens(candidate, model_name=model_name, tokenizer=tokenizer) > max_tokens and tail:
                tail_tokens = count_tokens(tail, model_name=model_name, tokenizer=tokenizer)
                tail = _tail_tokens(tail, max(1, tail_tokens - 8), model_name=model_name, tokenizer=tokenizer)
                candidate = f"{tail}\n{chunk}" if tail else chunk
            overlapped.append(candidate)
        chunks = overlapped

    return [chunk for chunk in chunks if chunk]


def _normalize_markdown(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _markdown_blocks(text: str, title: str | None = None) -> list[dict]:
    """Split Markdown into sections while retaining a complete heading path."""

    normalized = _normalize_markdown(text)
    document_title = title
    current_path: list[str] = []
    current_lines: list[str] = []
    blocks: list[dict] = []

    def flush() -> None:
        body = "\n".join(current_lines).strip()
        if not body:
            return
        path: list[str] = []
        if document_title:
            path.append(document_title)
        path.extend(current_path)
        if body or path:
            prefix = " > ".join(path)
            content = f"{prefix}\n\n{body}".strip()
            blocks.append({"heading_path": path, "body": body, "content": content})

    for line in normalized.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if not heading:
            current_lines.append(line)
            continue

        flush()
        level = len(heading.group(1))
        heading_text = heading.group(2).strip()
        if level == 1:
            if not document_title:
                document_title = heading_text
            current_path = []
        else:
            current_path = current_path[:level - 2] + [heading_text]

    flush()
    return blocks


def chunk_markdown(
    text: str,
    *,
    title: str | None = None,
    max_tokens: int = EMBEDDING_CHUNK_MAX_TOKENS,
    overlap_tokens: int = EMBEDDING_CHUNK_OVERLAP_TOKENS,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> list[dict]:
    """Chunk Markdown by heading sections and recursive token fallback."""

    chunks: list[dict] = []
    normalized = _normalize_markdown(text)
    if count_tokens(normalized, model_name=model_name, tokenizer=tokenizer) <= max_tokens:
        first_heading = next(
            (line.lstrip("# ").strip() for line in normalized.splitlines() if line.startswith("#")),
            "",
        )
        heading_path = title or first_heading
        return [{
            "content": normalized,
            "heading_path": heading_path,
            "token_count": count_tokens(normalized, model_name=model_name, tokenizer=tokenizer),
        }]

    for block in _markdown_blocks(text, title=title):
        if count_tokens(block["content"], model_name=model_name, tokenizer=tokenizer) <= max_tokens:
            bodies = [block["body"]]
        else:
            prefix = " > ".join(block["heading_path"])
            prefix_tokens = count_tokens(prefix, model_name=model_name, tokenizer=tokenizer)
            body_budget = max(1, max_tokens - prefix_tokens - 8)
            bodies = recursive_token_split(
                block["body"],
                max_tokens=body_budget,
                overlap_tokens=overlap_tokens,
                model_name=model_name,
                tokenizer=tokenizer,
            )

        prefix = " > ".join(block["heading_path"])
        for body in bodies:
            content = f"{prefix}\n\n{body}".strip()
            chunks.append({
                "content": content,
                "heading_path": " > ".join(block["heading_path"]),
                "token_count": count_tokens(content, model_name=model_name, tokenizer=tokenizer),
            })
    return chunks


def chunk_plain_text(
    text: str,
    *,
    heading_path: list[str] | None = None,
    max_tokens: int = EMBEDDING_CHUNK_MAX_TOKENS,
    overlap_tokens: int = EMBEDDING_CHUNK_OVERLAP_TOKENS,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> list[dict]:
    """Chunk unstructured tenant text by paragraphs with recursive fallback."""

    path = [item for item in (heading_path or []) if item]
    prefix = " > ".join(path)
    prefix_tokens = count_tokens(prefix, model_name=model_name, tokenizer=tokenizer)
    body_budget = max(1, max_tokens - prefix_tokens - 8)
    bodies = recursive_token_split(
        text.strip(),
        max_tokens=body_budget,
        overlap_tokens=overlap_tokens,
        model_name=model_name,
        tokenizer=tokenizer,
    )
    return [
        {
            "content": f"{prefix}\n\n{body}".strip() if prefix else body,
            "heading_path": prefix,
            "token_count": count_tokens(
                f"{prefix}\n\n{body}".strip() if prefix else body,
                model_name=model_name,
                tokenizer=tokenizer,
            ),
        }
        for body in bodies
    ]


def split_oversized_code_chunk(
    chunk: dict,
    *,
    max_tokens: int = EMBEDDING_CHUNK_MAX_TOKENS,
    overlap_tokens: int = EMBEDDING_CHUNK_OVERLAP_TOKENS,
    model_name: str | None = None,
    tokenizer: Any | None = None,
) -> list[dict]:
    """Split one AST chunk while preserving its file, class, and function header."""

    content = chunk.get("content", "").strip()
    if count_tokens(content, model_name=model_name, tokenizer=tokenizer) <= max_tokens:
        return [chunk]

    lines = content.splitlines()
    code_marker_index = next((i for i, line in enumerate(lines) if line.strip() == "code:"), None)
    marker = code_marker_index if code_marker_index is not None else min(len(lines) - 1, 4)
    header = "\n".join(lines[:marker + 1]).strip()
    body = "\n".join(lines[marker + 1:]).strip()
    header_tokens = count_tokens(header, model_name=model_name, tokenizer=tokenizer)
    body_budget = max(1, max_tokens - header_tokens - 8)
    bodies = recursive_token_split(
        body,
        max_tokens=body_budget,
        overlap_tokens=overlap_tokens,
        model_name=model_name,
        tokenizer=tokenizer,
    )

    results: list[dict] = []
    total = len(bodies)
    for index, body_piece in enumerate(bodies):
        content_piece = f"{header}\n{body_piece}".strip()
        metadata = dict(chunk.get("metadata", {}))
        metadata.update({
            "chunking": "code_ast_token_split",
            "is_partial": True,
            "part_index": index,
            "part_count": total,
            "token_count": count_tokens(content_piece, model_name=model_name, tokenizer=tokenizer),
        })
        results.append({"content": content_piece, "metadata": metadata})
    return results
