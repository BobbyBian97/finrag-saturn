#!/usr/bin/env python
"""T0-1 检索探针评估：BM25 基线 vs 双路 hybrid（不调 LLM 生成答案）。

指标：doc 级 hit@k、MRR（均值与 P50）、逐探针命中率 P50、双路 vs BM25 的
P50 相对提升；正/负例 raw 分数分布（分位数）；按「负例拒答率 ≥90% 且正例
误拒 ≤10%」扫描阈值并给出建议值与分离带。

embedding 口径：
- real：真实 bge-m3 @ Ollama /v1/embeddings（缺省）；
- fake：确定性哈希伪向量，仅供单测/离线管线复算，必须显式 --embedding fake，
  绝不静默降级；fake 结果不得用于质量结论。

用法：
    PYTHONPATH=src python scripts/t0_eval_retrieval.py \
        --db ../finrag-saturn-local/data/experiments/t0/finrag-demo.db \
        --probes ../finrag-saturn-local/data/experiments/t0/probes.json \
        --mode both --out ../finrag-saturn-local/data/experiments/t0/eval-demo.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "src", _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from finrag_saturn.adapters.openai_compat.embedding import (
    OpenAICompatEmbeddingProvider,
)
from finrag_saturn.adapters.stores.hybrid_index import (
    Bm25Retriever,
    HybridIndex,
    VectorRetriever,
)
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.generation.refusal import SCORED_ROUTES
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.types import AccessFilter, DataLevel

import t0_probe_lib as lib

logger = logging.getLogger("t0_eval")

_ALL_ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"*"}), allowed_levels=frozenset(DataLevel)
)


class FakeEmbedder:
    """确定性哈希伪向量（--embedding fake 显式指定；仅管线复算用）。"""

    def __init__(self, *, seed: int, dim: int) -> None:
        self.seed = seed
        self.dim = dim
        self._cache: dict[str, list[float]] = {}

    def _vec(self, text: str) -> list[float]:
        key = f"{self.seed}:{text}"
        if key not in self._cache:
            state = int.from_bytes(
                hashlib.sha256(key.encode("utf-8")).digest()[:4], "little"
            )
            arr = np.random.RandomState(state).standard_normal(self.dim)
            norm = float(np.linalg.norm(arr))
            self._cache[key] = (
                (arr / norm if norm > 0 else arr).astype("float32").tolist()
            )
        return self._cache[key]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="T0-1 检索探针评估")
    parser.add_argument("--db", required=True, help="目标库（只读检索）")
    parser.add_argument(
        "--probes", required=True, help="冻结探针 JSON（t0_build_probes 产物）"
    )
    parser.add_argument(
        "--mode",
        choices=("bm25", "hybrid", "both"),
        default="both",
        help="bm25=纯 BM25 基线（无向量）；hybrid=双路；both=双容器对比",
    )
    parser.add_argument("--k", type=int, default=5, help="hit@k 的 k（默认 5）")
    parser.add_argument(
        "--candidate-k", type=int, default=30, help="双路融合候选窗口（默认 30）"
    )
    parser.add_argument("--rrf-k", type=int, default=60)
    parser.add_argument(
        "--embedding",
        choices=("real", "fake"),
        default="real",
        help="real=bge-m3；fake=确定性伪向量（必须显式指定）",
    )
    parser.add_argument(
        "--embedding-base-url", default="http://127.0.0.1:11434/v1"
    )
    parser.add_argument("--embedding-model", default="bge-m3")
    parser.add_argument("--embedding-batch-size", type=int, default=32)
    parser.add_argument("--embedding-dim", type=int, default=1024)
    parser.add_argument("--seed", type=int, default=20261118, help="fake 向量种子")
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


def raw_max_of(hits) -> float | None:
    """命中的最大原始分（仅 vector/rerank 口径）；无原始分 → None（空检索同义）。"""
    raws = [
        h.raw_score
        for h in hits
        if h.raw_score is not None and h.raw_route in SCORED_ROUTES
    ]
    return max(raws) if raws else None


def build_retriever(store: SqliteStore, *, embedder, rrf_k: int, candidate_k: int):
    """bm25 模式 embedder=None：查询路径无向量（容器级关闭）。"""
    index = HybridIndex(store=store, embedder=embedder, prefix_enabled=True)
    vector = VectorRetriever(index, embedder) if embedder is not None else None
    return HybridRetriever(
        bm25=Bm25Retriever(index), vector=vector, rrf_k=rrf_k, candidate_k=candidate_k
    )


def run_mode(
    store: SqliteStore,
    *,
    mode: str,
    probes: dict,
    k: int,
    rrf_k: int,
    candidate_k: int,
    embedder,
) -> dict:
    retriever = build_retriever(
        store,
        embedder=embedder if mode == "hybrid" else None,
        rrf_k=rrf_k,
        candidate_k=candidate_k,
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
    scan = (
        lib.scan_thresholds(pos_raws, neg_raws)
        if mode == "hybrid"
        else {
            "feasible": False,
            "bands": [],
            "recommended": None,
            "reason": "bm25 模式无原始分（raw=None），阈值口径 N/A",
            "grid": [],
        }
    )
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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    probes = load_probes(args.probes)
    probes_sha = lib.sha256_file(args.probes)
    logger.info(
        "探针 %d 正 + %d 负（fingerprint=%s）",
        len(probes["positives"]),
        len(probes["negatives"]),
        probes_sha[:12],
    )

    embedder = None
    dim = None
    store = SqliteStore(args.db)
    try:
        if args.mode in {"hybrid", "both"}:
            if args.embedding == "real":
                embedder = OpenAICompatEmbeddingProvider(
                    base_url=args.embedding_base_url,
                    api_key="ollama",
                    model=args.embedding_model,
                    batch_size=args.embedding_batch_size,
                    timeout=300.0,
                    max_retries=3,
                )
                dim = len(embedder.embed_query("T0-1 维度探测：FinRAG-Saturn"))
                if dim != args.embedding_dim:
                    raise SystemExit(
                        f"embedding 维度 {dim} 与预期 {args.embedding_dim} 不符"
                    )
            else:
                dim = args.embedding_dim
                embedder = FakeEmbedder(seed=args.seed, dim=dim)
                logger.warning(
                    "fake embedding 模式：仅管线复算，结果不得用于质量结论。"
                )
            logger.info(
                "embedding=%s dim=%d model=%s",
                args.embedding,
                dim,
                args.embedding_model if args.embedding == "real" else "fake",
            )

        report: dict = {
            "script": "t0_eval_retrieval",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "db": str(Path(args.db).resolve()),
            "probes_fingerprint": probes_sha,
            "probes_generated_at": probes.get("generated_at"),
            "embedding": {
                "kind": args.embedding,
                "model": (
                    args.embedding_model
                    if args.mode in {"hybrid", "both"} and args.embedding == "real"
                    else None
                ),
                "dim": dim,
                "rrf_k": args.rrf_k,
                "candidate_k": args.candidate_k,
            },
        }

        modes = ("bm25", "hybrid") if args.mode == "both" else (args.mode,)
        results: dict[str, dict] = {}
        for mode in modes:
            logger.info("评估模式 %s（k=%d）……", mode, args.k)
            results[mode] = run_mode(
                store,
                mode=mode,
                probes=probes,
                k=args.k,
                rrf_k=args.rrf_k,
                candidate_k=args.candidate_k,
                embedder=embedder,
            )
            m = results[mode]["metrics"]
            logger.info(
                "%s：hit@%d=%.3f MRR=%.3f MRR_P50=%.3f neg_empty=%.2f",
                mode,
                args.k,
                m["hit_at_k"],
                m["mrr_mean"],
                m["mrr_p50"],
                results[mode]["negative_empty_rate"],
            )
            if results[mode]["threshold_scan"]["recommended"] is not None:
                logger.info(
                    "%s 阈值建议：%s（可行带 %s）",
                    mode,
                    results[mode]["threshold_scan"]["recommended"],
                    results[mode]["threshold_scan"]["bands"],
                )
            elif mode == "hybrid":
                logger.warning(
                    "%s 阈值扫描无可行带：%s（按实测分布重新标定，不预设）",
                    mode,
                    results[mode]["threshold_scan"]["reason"],
                )

        report["results"] = results
        if args.mode == "both":
            base = results["bm25"]["metrics"]
            treat = results["hybrid"]["metrics"]
            report["lift"] = {
                "hit_at_k_relative": lib.relative_lift(
                    base["hit_at_k"], treat["hit_at_k"]
                ),
                "mrr_p50_relative": lib.relative_lift(
                    base["mrr_p50"], treat["mrr_p50"]
                ),
                "mrr_mean_relative": lib.relative_lift(
                    base["mrr_mean"], treat["mrr_mean"]
                ),
            }
            logger.info(
                "双路 vs BM25：hit@%d 相对提升 %s；MRR_P50 相对提升 %s",
                args.k,
                _fmt_pct(report["lift"]["hit_at_k_relative"]),
                _fmt_pct(report["lift"]["mrr_p50_relative"]),
            )

        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
            logger.info("报告已写入 %s", args.out)
        else:
            print(text)
        return 0
    finally:
        store.close()


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "N/A（基线为 0）"
    return f"{value * 100:+.1f}%"


if __name__ == "__main__":
    raise SystemExit(main())
