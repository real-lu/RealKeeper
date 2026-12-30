"""Full evaluation: all questions from eval_questions.json, RRF-only vs RRF + rerank.

Usage:
    cd backend
    python -m app.tests.eval_rag_full
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import app.services.rag_service as rag  # noqa: E402


def load_questions() -> list[tuple[str, str]]:
    path = Path(__file__).resolve().parent / "eval_questions.json"
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return [(item["question"], item["source"]) for item in raw]


def run_pipeline(questions: list[tuple[str, str]], rerank_on: bool) -> dict:
    rag._reranker = None
    rag._reranker_checked = not rerank_on

    if rerank_on:
        rag._get_reranker()  # warmup: load model once before timing

    hits_at_1 = 0
    hits_at_3 = 0
    reciprocal_ranks: list[float] = []
    latencies: list[float] = []
    per_question: list[dict] = []

    for query, expected in questions:
        started = time.time()
        recall_size = 8
        channels = rag._parallel_recall(query, recall_size, rag._COLLECTION_NAME)
        fused = rag._rrf_fuse(channels)
        results = rag._rerank(query, fused, 3)
        if not results:
            results = rag._keyword_query(query, 3)
        elapsed = time.time() - started
        latencies.append(elapsed)

        sources = [r["source"].split("/")[-1] for r in results]
        rank = None
        for i, src in enumerate(sources):
            if src == expected:
                rank = i + 1
                break

        if rank == 1:
            hits_at_1 += 1
        if rank is not None and rank <= 3:
            hits_at_3 += 1
        rr = 1.0 / rank if rank else 0.0
        reciprocal_ranks.append(rr)

        per_question.append({
            "question": query[:40],
            "expected": expected,
            "rank": rank,
            "sources": sources[:3],
            "latency": round(elapsed, 3),
        })

    n = len(questions)
    return {
        "total": n,
        "recall_at_1": hits_at_1 / n,
        "recall_at_3": hits_at_3 / n,
        "mrr": sum(reciprocal_ranks) / n,
        "avg_latency": sum(latencies) / n,
        "per_question": per_question,
    }


def main():
    questions = load_questions()
    print(f"评测集: {len(questions)} 题（eval_questions.json 全量）\n")

    print("=== Group A: 仅 RRF（无重排）===")
    a = run_pipeline(questions, rerank_on=False)
    print(f"Recall@1: {a['recall_at_1']:.0%}  Recall@3: {a['recall_at_3']:.0%}  "
          f"MRR: {a['mrr']:.3f}  延迟: {a['avg_latency']:.3f}s\n")

    print("=== Group B: RRF + CrossEncoder 重排 ===")
    b = run_pipeline(questions, rerank_on=True)
    print(f"Recall@1: {b['recall_at_1']:.0%}  Recall@3: {b['recall_at_3']:.0%}  "
          f"MRR: {b['mrr']:.3f}  延迟: {b['avg_latency']:.3f}s\n")

    print("=== 逐题对比（仅显示 rank 变化）===")
    for qa, qb in zip(a["per_question"], b["per_question"]):
        if qa["rank"] != qb["rank"]:
            arrow = "↑" if (qb["rank"] or 99) < (qa["rank"] or 99) else "↓"
            print(f"  {arrow} {qa['question']}…  RRF rank={qa['rank']} → rerank rank={qb['rank']}  "
                  f"expected={qa['expected']}")

    misses_a = [q for q in a["per_question"] if q["rank"] is None]
    misses_b = [q for q in b["per_question"] if q["rank"] is None]
    if misses_a:
        print(f"\nRRF-only miss ({len(misses_a)} 题):")
        for q in misses_a:
            print(f"  ✗ {q['question']}…  got={q['sources']}")
    if misses_b:
        print(f"\nRRF+rerank miss ({len(misses_b)} 题):")
        for q in misses_b:
            print(f"  ✗ {q['question']}…  got={q['sources']}")


if __name__ == "__main__":
    main()
