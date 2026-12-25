"""A/B evaluation: RRF-only vs RRF + CrossEncoder rerank on the SOP knowledge base.

Bypasses the result cache by calling the internal pipeline functions directly,
so both arms measure pure retrieval quality.

Usage:
    cd backend
    python -m app.tests.eval_rag_ab          # requires RAG_VECTOR_ENABLED=true
                                             # (downloads the reranker on first run)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import app.services.rag_service as rag  # noqa: E402

QUESTIONS: list[tuple[str, str]] = [
    ("如何提升高毛利产品的曝光和转化率？", "high_margin_sku_strategy.md"),
    ("爆款产品销量突然下降应该排查哪些方面？", "high_margin_sku_strategy.md"),
    ("节假日客流上涨但利润没涨，可能是什么原因？", "holiday_marketing_playbook.md"),
    ("节假日营销前需要做哪些准备工作？", "holiday_marketing_playbook.md"),
    ("门店附近有音乐节或展会活动，怎么抓住短期客流？", "local_event_marketing_case.md"),
    ("本地活动结束后的复盘应该关注哪些指标？", "local_event_marketing_case.md"),
    ("门店最近客流持续下降，应该按什么顺序排查原因？", "low_traffic_store_recovery.md"),
    ("客流下降时如何判断是外卖平台流量问题还是门店服务问题？", "low_traffic_store_recovery.md"),
    ("顾客给差评说菜品难吃应该怎么回复？", "negative_review_response_sop.md"),
    ("收到恶意差评的正确处理流程是什么？", "negative_review_response_sop.md"),
    ("雨天外卖订单暴增配送超时怎么处理？", "rainy_day_delivery_sop.md"),
    ("雨天运力不足时如何调整外卖范围？", "rainy_day_delivery_sop.md"),
    ("新店开业前一周需要准备哪些物料？", "new_store_launch_checklist.md"),
    ("新店开业的员工培训重点是什么？", "new_store_launch_checklist.md"),
    ("退单率突然升高应该检查哪些环节？", "refund_rate_reduction_sop.md"),
    ("如何降低外卖平台的退单率？", "refund_rate_reduction_sop.md"),
    ("门店营业额连续下滑该怎么分析？", "low_traffic_store_recovery.md"),
    ("外卖平台评分低怎么提升？", "negative_review_response_sop.md"),
    ("开业当天需要注意什么细节？", "new_store_launch_checklist.md"),
    ("暴雨天要不要暂停外卖业务？", "rainy_day_delivery_sop.md"),
]

TOP_K = 3
RECALL_PER_CHANNEL = 8


def run_pipeline(rerank_on: bool) -> dict:
    """Run all questions through the retrieval pipeline with/without rerank."""
    rag._reranker = None
    rag._reranker_checked = not rerank_on  # True pins _get_reranker() to None

    hits_at_1 = 0
    hits_at_3 = 0
    reciprocal_ranks: list[float] = []
    latencies: list[float] = []

    for query, expected in QUESTIONS:
        started = time.time()
        channels = rag._parallel_recall(query, RECALL_PER_CHANNEL, rag._COLLECTION_NAME)
        fused = rag._rrf_fuse(channels)
        results = rag._rerank(query, fused, TOP_K)
        latencies.append(time.time() - started)

        for rank, doc in enumerate(results, start=1):
            if expected in doc.get("source", ""):
                hits_at_3 += 1
                if rank == 1:
                    hits_at_1 += 1
                reciprocal_ranks.append(1.0 / rank)
                break
        else:
            reciprocal_ranks.append(0.0)

    n = len(QUESTIONS)
    return {
        "recall@1": hits_at_1 / n,
        "recall@3": hits_at_3 / n,
        "mrr": sum(reciprocal_ranks) / n,
        "avg_latency": sum(latencies) / len(latencies),
        "n": n,
    }


def main() -> None:
    print(f"Questions: {len(QUESTIONS)}, top_k: {TOP_K}, recall per channel: {RECALL_PER_CHANNEL}")

    print("\n== warmup (vector index) ==")
    rag.query_knowledge("预热", top_k=2)

    print("== A: RRF only (no rerank) ==")
    a = run_pipeline(rerank_on=False)
    print(f"  recall@1={a['recall@1']:.2%}  recall@3={a['recall@3']:.2%}  "
          f"MRR={a['mrr']:.4f}  avg_latency={a['avg_latency']:.2f}s")

    print("== B: RRF + bge-reranker-base ==")
    b = run_pipeline(rerank_on=True)
    print(f"  recall@1={b['recall@1']:.2%}  recall@3={b['recall@3']:.2%}  "
          f"MRR={b['mrr']:.4f}  avg_latency={b['avg_latency']:.2f}s")

    print("\n== delta (B - A) ==")
    print(f"  recall@1 {(b['recall@1'] - a['recall@1']):+.2%}  "
          f"recall@3 {(b['recall@3'] - a['recall@3']):+.2%}  "
          f"MRR {(b['mrr'] - a['mrr']):+.4f}  "
          f"latency {(b['avg_latency'] - a['avg_latency']):+.2f}s")


if __name__ == "__main__":
    main()
