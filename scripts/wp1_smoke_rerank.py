#!/usr/bin/env python
"""WP-1 rerank 接线冒烟：进程内检索栈直连 Xinference /v1/rerank（只读）。

不起生产 API：仅装配 store/index/embedder（bootstrap 窄函数，零副作用，
同 t3_eval_distributed.py 口径）+ RerankStage，对 1-2 个冻结正例探针执行
「hybrid 检索（top_k=candidate_k）→ rerank（top_k=top_k）」，断言：

  1. settings.rerank_enable 为 True 且 rerank_base_url 生效；
  2. 最终 hits 全部 raw_route == "rerank"（精排覆盖生效）；
  3. 每个 hit 的 raw_score == score（rerank 分即拒答阈值输入分）。

探针文件本体绝不改动（只读 + SHA256 校验）。
用法（仓库根目录，.env 已接 FINRAG_RERANK_* 三项）：
    .venv/Scripts/python.exe scripts/wp1_smoke_rerank.py
"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "src", _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _local_paths  # noqa: E402

from finrag_saturn.adapters.openai_compat.rerank import OpenAICompatRerankProvider
from finrag_saturn.adapters.stores.distributed_index import (
    DistributedBm25Retriever,
    DistributedVectorRetriever,
)
from finrag_saturn.bootstrap import _build_embedder, _build_index, _build_store
from finrag_saturn.config import load_app_settings
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.types import AccessFilter, DataLevel

logger = logging.getLogger("wp1-smoke")

# 冻结探针指纹（T0-2 定标资产；A4 校验同值）。
FROZEN_PROBES_SHA256 = "df458df997478704f020c098032cf6e08b792be81a50909dae379bbcfc94c6ba"

_ALL_ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"*"}), allowed_levels=frozenset(DataLevel)
)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S",
    )
    settings = load_app_settings()
    # ---- 判据 1：env 接线生效 ----
    assert settings.rerank_enable is True, "settings.rerank_enable 不为 True"
    assert settings.rerank_model == "bge-reranker-v2-m3", settings.rerank_model
    assert (
        settings.rerank_base_url.rstrip("/") == "http://127.0.0.1:9997/v1"
    ), settings.rerank_base_url
    print(f"[settings] rerank_enable={settings.rerank_enable}")
    print(f"[settings] rerank_base_url={settings.rerank_base_url}")
    print(f"[settings] rerank_model={settings.rerank_model}")
    print(f"[settings] candidate_k={settings.candidate_k} top_k={settings.top_k}")

    probes_path = _local_paths.data_dir() / "experiments" / "t0" / "probes.json"
    digest = hashlib.sha256(probes_path.read_bytes()).hexdigest()
    print(f"[probes] sha256={digest}")
    assert digest == FROZEN_PROBES_SHA256, "探针指纹与冻结值不符，拒绝冒烟"
    probes = json.loads(probes_path.read_text(encoding="utf-8"))

    # ---- 装配（bootstrap 窄函数；不 seed、不建 QA 容器，只读检索） ----
    store = _build_store(settings)
    embedder = _build_embedder(settings)
    index = _build_index(settings, store, embedder)
    retriever = HybridRetriever(
        bm25=DistributedBm25Retriever(index),
        vector=DistributedVectorRetriever(index, embedder),
        rrf_k=settings.rrf_k,
        candidate_k=settings.candidate_k,
    )
    reranker = RerankStage(
        OpenAICompatRerankProvider(
            base_url=settings.rerank_base_url or settings.base_url,
            api_key=settings.api_key,
            model=settings.rerank_model,
            timeout=settings.timeout,
            max_retries=settings.max_retries,
        )
    )
    try:
        ok = True
        for probe in probes["positives"][:2]:
            question = probe["question"]
            expected_doc = probe["ground_truth"]["doc_id"]
            t0 = time.perf_counter()
            hits = retriever.retrieve(
                question, top_k=settings.candidate_k, access=_ALL_ACCESS
            )
            t_retrieve = time.perf_counter() - t0
            t0 = time.perf_counter()
            reranked = reranker.rerank(question, hits, top_k=settings.top_k)
            t_rerank = time.perf_counter() - t0

            # ---- 判据 2/3：精排覆盖 + score 即原始分 ----
            assert reranked, "rerank 后 hits 为空"
            for hit in reranked:
                assert hit.raw_route == "rerank", f"raw_route={hit.raw_route!r}"
                assert hit.route == "rerank", f"route={hit.route!r}"
                assert (
                    hit.raw_score is not None
                    and hit.raw_score == hit.score
                ), f"raw_score={hit.raw_score!r} score={hit.score!r}"

            top_docs = [h.chunk.doc_id for h in reranked]
            hit_ground_truth = expected_doc in top_docs
            print(
                f"[probe {probe['id']}] retrieve={t_retrieve * 1000:.0f}ms "
                f"rerank={t_rerank * 1000:.0f}ms hits={len(reranked)} "
                f"ground_truth_hit@{settings.top_k}={hit_ground_truth}"
            )
            for rank, hit in enumerate(reranked[:3], 1):
                print(
                    f"    #{rank} score={hit.score:.6f} "
                    f"raw_route={hit.raw_route} doc={hit.chunk.doc_id[:12]}"
                )
            ok = ok and True
        print("SMOKE PASS：raw_route=rerank、raw_score==score 全部断言通过")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
