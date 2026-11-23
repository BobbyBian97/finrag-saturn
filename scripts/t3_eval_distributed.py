#!/usr/bin/env python
"""R3/T2b 分布式检索探针复测：Meili(BM25) / Qdrant(向量) / RRF 混合（不调 LLM）。

与 ``t0_eval_retrieval.py`` 同口径（同一冻结探针、同一指标与阈值扫描），
但检索走 **生产分布式引擎**（PG 事实源 + Qdrant + Meili），用于回答：
T2 切换后检索质量与拒答分数分布是否与 T0 基线一致（无回归）。

构建零副作用：只装配 store/index/embedder（bootstrap 窄函数），不 seed
admin、不 prune 会话/审计、不建 QA 容器；只读检索。

用法:
    FINRAG_ENV_FILE=.env PYTHONPATH=src python scripts/t3_eval_distributed.py \\
        --probes ../finrag-saturn-local/data/experiments/t0/probes.json --mode all \\
        --out ../finrag-saturn-local/data/experiments/t3/eval-distributed-20261119.json

    # 可选：附带 T0 基线对比（lift 段）
    ... --baseline ../finrag-saturn-local/data/experiments/t0/eval-full.json
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "src", _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from finrag_saturn.adapters.stores.distributed_index import (
    DistributedBm25Retriever,
    DistributedVectorRetriever,
)
from finrag_saturn.bootstrap import _build_embedder, _build_index, _build_store
from finrag_saturn.config import load_app_settings
from finrag_saturn.core.generation.refusal import SCORED_ROUTES
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.types import AccessFilter, DataLevel

import t0_probe_lib as lib

logger = logging.getLogger("t3_eval")

_ALL_ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"*"}), allowed_levels=frozenset(DataLevel)
)


def raw_max_of(hits) -> float | None:
    """命中的最大原始分（仅 vector/rerank 口径）；无原始分 → None。"""
    raws = [
        h.raw_score
        for h in hits
        if h.raw_score is not None and h.raw_route in SCORED_ROUTES
    ]
    return max(raws) if raws else None


class _SingleRoute:
    """单路直通：vector 模式复用同一 run_mode 循环，不叠加 RRF。"""

    def __init__(self, route) -> None:
        self.route = route

    def retrieve(self, query, *, top_k, access):
        return self.route.retrieve(query, top_k=top_k, access=access)


def build_retriever(index, embedder, *, mode: str, rrf_k: int, candidate_k: int):
    """按模式返回检索器：bm25 / vector（单路直通） / hybrid（RRF）。"""
    bm25 = DistributedBm25Retriever(index)
    vector = (
        DistributedVectorRetriever(index, embedder) if embedder is not None else None
    )
    if mode == "bm25":
        return HybridRetriever(
            bm25=bm25, vector=None, rrf_k=rrf_k, candidate_k=candidate_k
        )
    if vector is None:
        raise SystemExit(f"{mode} 模式需要 embedding（FINRAG_EMBEDDING_ENABLE=true）")
    if mode == "vector":
        return _SingleRoute(vector)
    return HybridRetriever(
        bm25=bm25, vector=vector, rrf_k=rrf_k, candidate_k=candidate_k
    )


def run_mode(
    index,
    embedder,
    *,
    mode: str,
    probes: dict,
    k: int,
    rrf_k: int,
    candidate_k: int,
) -> dict:
    retriever = build_retriever(
        index, embedder, mode=mode, rrf_k=rrf_k, candidate_k=candidate_k
    )
    started = time.perf_counter()

    positive_rows: list[dict] = []
    for probe in probes["positives"]:
        t0 = time.perf_counter()
        hits = retriever.retrieve(probe["question"], top_k=k, access=_ALL_ACCESS)
        doc_ids = [h.chunk.doc_id for h in hits]
        expected = probe["ground_truth"]["doc_id"]
        hit = expected in doc_ids
        rank = doc_ids.index(expected) + 1 if hit else None
        positive_rows.append(
            {
                "id": probe["id"],
                "question": probe["question"],
                "corpus_id": probe["ground_truth"]["corpus_id"],
                "hit": hit,
                "rank": rank,
                "raw_max": raw_max_of(hits),
                "n_hits": len(hits),
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        )

    negative_rows: list[dict] = []
    for probe in probes["negatives"]:
        t0 = time.perf_counter()
        hits = retriever.retrieve(probe["question"], top_k=k, access=_ALL_ACCESS)
        negative_rows.append(
            {
                "id": probe["id"],
                "kind": probe["kind"],
                "question": probe["question"],
                "empty": not hits,
                "raw_max": raw_max_of(hits),
                "n_hits": len(hits),
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        )

    metrics = lib.compute_retrieval_metrics(positive_rows)
    pos_raws = [row["raw_max"] for row in positive_rows]
    neg_raws = [row["raw_max"] for row in negative_rows]
    raw_available = any(v is not None for v in (*pos_raws, *neg_raws))
    if mode == "bm25":
        scan = {
            "feasible": False,
            "bands": [],
            "recommended": None,
            "reason": "bm25 模式无原始分（raw=None），阈值口径 N/A",
            "grid": [],
        }
    else:
        scan = lib.scan_thresholds(pos_raws, neg_raws)
    elapsed = round(time.perf_counter() - started, 2)
    return {
        "mode": mode,
        "k": k,
        "raw_score_available": raw_available,
        "metrics": metrics,
        "positive_raw_distribution": lib.distribution_summary(pos_raws),
        "negative_raw_distribution": lib.distribution_summary(neg_raws),
        "negative_empty_rate": (
            sum(1 for r in negative_rows if r["empty"]) / len(negative_rows)
            if negative_rows
            else 0.0
        ),
        "threshold_scan": scan,
        "latency": {
            "total_sec": elapsed,
            "per_probe_ms_p50": lib.quantile(
                sorted(r["latency_ms"] for r in positive_rows), 0.5
            ),
        },
        "positives": positive_rows,
        "negatives": negative_rows,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="R3 分布式检索探针复测")
    parser.add_argument("--probes", required=True, help="冻结探针 JSON")
    parser.add_argument(
        "--mode",
        choices=("bm25", "vector", "hybrid", "all"),
        default="all",
        help="all = bm25 + vector + hybrid（默认）",
    )
    parser.add_argument("--k", type=int, default=5, help="hit@k 的 k（默认 5）")
    parser.add_argument("--candidate-k", type=int, default=None)
    parser.add_argument("--rrf-k", type=int, default=None)
    parser.add_argument("--baseline", default="", help="T0 eval JSON（可选 lift 对比）")
    parser.add_argument("--out", default="", help="JSON 报告输出路径（缺省 stdout）")
    return parser


def load_probes(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != "t0-probes/1":
        raise SystemExit(f"探针文件 schema 不识别：{path}")
    if not data.get("frozen"):
        raise SystemExit(f"探针文件未冻结，拒绝评估：{path}")
    if not data.get("positives") or not data.get("negatives"):
        raise SystemExit(f"探针文件正/负例为空：{path}")
    return data


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    settings = load_app_settings()
    if settings.index_backend != "distributed":
        raise SystemExit(
            "本脚本只测分布式后端；FINRAG_INDEX_BACKEND="
            f"{settings.index_backend}（期望 distributed）"
        )
    probes = load_probes(args.probes)
    probes_sha = lib.sha256_file(args.probes)
    rrf_k = settings.rrf_k if args.rrf_k is None else args.rrf_k
    candidate_k = (
        settings.candidate_k if args.candidate_k is None else args.candidate_k
    )
    logger.info(
        "探针 %d 正 + %d 负（fingerprint=%s）；backends: store=%s index=%s dim=%s",
        len(probes["positives"]),
        len(probes["negatives"]),
        probes_sha[:12],
        settings.store_backend,
        settings.index_backend,
        settings.embedding_dim,
    )

    store = _build_store(settings)
    embedder = _build_embedder(settings)
    index = _build_index(settings, store, embedder)
    modes = (
        ("bm25", "vector", "hybrid")
        if args.mode == "all"
        else (args.mode,)
    )
    results: dict[str, dict] = {}
    for mode in modes:
        logger.info("模式 %s 开始", mode)
        results[mode] = run_mode(
            index,
            embedder,
            mode=mode,
            probes=probes,
            k=args.k,
            rrf_k=rrf_k,
            candidate_k=candidate_k,
        )
        m = results[mode]["metrics"]
        logger.info(
            "模式 %s 完成：hit@%d=%.3f mrr=%.3f p50_latency=%.1fms",
            mode,
            args.k,
            m["hit_at_k"],
            m["mrr_mean"],
            results[mode]["latency"]["per_probe_ms_p50"],
        )

    report: dict = {
        "script": "t3_eval_distributed",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "env": {
            "store_backend": settings.store_backend,
            "index_backend": settings.index_backend,
            "embedding_model": settings.embedding_model,
            "embedding_dim": settings.embedding_dim,
            "qdrant_url": settings.qdrant_url,
            "meili_url": settings.meili_url,
            "rrf_k": rrf_k,
            "candidate_k": candidate_k,
        },
        "probes_fingerprint": probes_sha,
        "probes_generated_at": probes.get("generated_at"),
        "probes_corpus_snapshot": probes.get("corpus_snapshot"),
        "results": results,
    }
    if args.baseline:
        base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        lift: dict[str, dict] = {}
        for mode, result in results.items():
            base_result = (base.get("results") or {}).get(mode)
            if not base_result:
                continue
            lift[mode] = {
                "hit_at_k": lib.relative_lift(
                    base_result["metrics"]["hit_at_k"],
                    result["metrics"]["hit_at_k"],
                ),
                "mrr_mean": lib.relative_lift(
                    base_result["metrics"]["mrr_mean"],
                    result["metrics"]["mrr_mean"],
                ),
                "baseline": {
                    "hit_at_k": base_result["metrics"]["hit_at_k"],
                    "mrr_mean": base_result["metrics"]["mrr_mean"],
                },
            }
        report["lift_vs_baseline"] = lift
        report["baseline"] = args.baseline

    payload = json.dumps(report, ensure_ascii=False, indent=1)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload, encoding="utf-8")
        logger.info("报告已写入 %s", out)
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
