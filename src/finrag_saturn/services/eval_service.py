"""F-12 离线评测：检索命中、引用与拒答指标（运行档案文件持久化）。

设计取舍：
- 评测运行不是问答事实源，不引入新表/迁移；每次运行写一个 JSON 文件到
  ``{data_dir}/eval/runs/<run_id>.json``，API 列表/详情直接读取。
- 检索模式只跑检索（不调用 LLM，快）；完整模式额外调用问答链路，评估
  引用与拒答。评测用户为 sysadmin，拥有全语料访问权。
- 单次运行同步执行；上限 ``MAX_CASES``，避免把 API 线程占满。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from finrag_saturn.core.protocols import Authorizer, Retriever
from finrag_saturn.services.qa_service import QAService
from finrag_saturn.types import Answer, User

EVAL_USER = User(id="eval", username="eval", role="sysadmin")
MAX_CASES = 200
_MODES = frozenset({"retrieval", "full"})
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True)
class EvalCase:
    question: str
    expected_doc_ids: tuple[str, ...] = ()
    expect_refusal: bool | None = None
    expected_terms: tuple[str, ...] = ()


def _rate(values: Sequence[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 6)


def _retrieval_scores(
    expected: tuple[str, ...], retrieved: Sequence[str]
) -> tuple[bool | None, float | None, float | None]:
    if not expected:
        return None, None, None
    expected_set = set(expected)
    ranks = [
        index + 1
        for index, doc_id in enumerate(retrieved)
        if doc_id in expected_set
    ]
    hit = bool(ranks)
    reciprocal_rank = 1.0 / ranks[0] if ranks else 0.0
    recall = len(expected_set.intersection(retrieved)) / len(expected_set)
    return hit, reciprocal_rank, recall


class EvalService:
    def __init__(
        self,
        *,
        data_dir: str,
        qa: QAService,
        retriever: Retriever,
        authorizer: Authorizer,
        top_k: int = 5,
    ) -> None:
        self.qa = qa
        self.retriever = retriever
        self.authorizer = authorizer
        self.top_k = max(1, top_k)
        self.run_dir = Path(data_dir) / "eval" / "runs"

    # ---- 运行 ----

    def run(
        self,
        cases: Sequence[EvalCase],
        *,
        mode: str = "retrieval",
        top_k: int | None = None,
        created_by: str = "",
    ) -> dict[str, Any]:
        if mode not in _MODES:
            raise ValueError(f"不支持的评测模式：{mode}")
        if not cases:
            raise ValueError("评测用例不能为空")
        if len(cases) > MAX_CASES:
            raise ValueError(f"单次评测最多 {MAX_CASES} 条用例")
        if mode == "full" and len(cases) > 20:
            # 完整模式逐条调用 LLM；同步请求必须可控，避免占满 API 线程。
            raise ValueError("完整问答模式单次最多 20 条用例")
        limit = max(1, min(int(top_k or self.top_k), 50))
        access = self.authorizer.access_filter(EVAL_USER)

        results: list[dict[str, Any]] = []
        for case in cases:
            results.append(self._run_case(case, mode=mode, top_k=limit, access=access))

        metrics = self._aggregate(results, mode=mode)
        run = {
            "id": uuid.uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_by": created_by,
            "mode": mode,
            "top_k": limit,
            "case_count": len(cases),
            "metrics": metrics,
            "results": results,
        }
        self._write(run)
        return run

    def _run_case(
        self, case: EvalCase, *, mode: str, top_k: int, access: Any
    ) -> dict[str, Any]:
        question = case.question.strip()
        result: dict[str, Any] = {
            "question": question,
            "expected_doc_ids": list(case.expected_doc_ids),
            "expect_refusal": case.expect_refusal,
            "expected_terms": list(case.expected_terms),
            "error": None,
        }
        if not question:
            result["error"] = "empty_question"
            result.update(
                {
                    "retrieved_doc_ids": [],
                    "hit": None,
                    "reciprocal_rank": None,
                    "recall": None,
                }
            )
            return result
        try:
            hits = self.retriever.retrieve(question, top_k=top_k, access=access)
            retrieved = [hit.chunk.doc_id for hit in hits]
            hit, reciprocal_rank, recall = _retrieval_scores(
                case.expected_doc_ids, retrieved
            )
            result.update(
                {
                    "retrieved_doc_ids": retrieved,
                    "hit": hit,
                    "reciprocal_rank": reciprocal_rank,
                    "recall": recall,
                }
            )
            if mode == "retrieval":
                return result

            answer: Answer = self.qa.ask(
                question, EVAL_USER, persist_question=False
            )
            cited = [citation.doc_id for citation in answer.citations]
            citation_precision, citation_recall = _citation_scores(
                case.expected_doc_ids, cited
            )
            terms = {
                term: term in answer.content for term in case.expected_terms
            }
            result.update(
                {
                    "refused": answer.refused,
                    "refusal_reason": answer.refusal_reason,
                    "refusal_correct": (
                        None
                        if case.expect_refusal is None
                        else answer.refused == case.expect_refusal
                    ),
                    "cited_doc_ids": cited,
                    "citation_precision": citation_precision,
                    "citation_recall": citation_recall,
                    "terms": terms,
                    "term_coverage": (
                        None
                        if not terms
                        else sum(1 for value in terms.values() if value)
                        / len(terms)
                    ),
                    "latency_ms": answer.latency_ms,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 单条失败不终止整批评测
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    @staticmethod
    def _aggregate(
        results: Sequence[dict[str, Any]], *, mode: str
    ) -> dict[str, Any]:
        metrics: dict[str, Any] = {
            "case_count": len(results),
            "error_count": sum(1 for item in results if item.get("error")),
            "hit_rate": _rate([item.get("hit") for item in results]),
            "mrr": _rate([item.get("reciprocal_rank") for item in results]),
            "recall": _rate([item.get("recall") for item in results]),
        }
        if mode == "full":
            metrics.update(
                {
                    "refusal_accuracy": _rate(
                        [item.get("refusal_correct") for item in results]
                    ),
                    "citation_precision": _rate(
                        [item.get("citation_precision") for item in results]
                    ),
                    "citation_recall": _rate(
                        [item.get("citation_recall") for item in results]
                    ),
                    "term_coverage": _rate(
                        [item.get("term_coverage") for item in results]
                    ),
                    "avg_latency_ms": _rate(
                        [
                            item.get("latency_ms")
                            for item in results
                            if item.get("latency_ms") is not None
                        ]
                    ),
                }
            )
        return metrics

    # ---- 持久化 ----

    def _write(self, run: dict[str, Any]) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        target = self.run_dir / f"{run['id']}.json"
        tmp = self.run_dir / f".{run['id']}.tmp"
        tmp.write_text(
            json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, target)

    def list_runs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        if not self.run_dir.exists():
            return []
        paths = sorted(
            self.run_dir.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )[: max(1, min(limit, 100))]
        runs: list[dict[str, Any]] = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            runs.append(
                {
                    "id": data.get("id"),
                    "created_at": data.get("created_at"),
                    "created_by": data.get("created_by"),
                    "mode": data.get("mode"),
                    "top_k": data.get("top_k"),
                    "case_count": data.get("case_count"),
                    "metrics": data.get("metrics"),
                }
            )
        return runs

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if not _RUN_ID_RE.fullmatch(run_id or ""):
            return None
        path = self.run_dir / f"{run_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None


def _citation_scores(
    expected: Sequence[str], cited: Sequence[str]
) -> tuple[float | None, float | None]:
    if not expected:
        return None, None
    expected_set = set(expected)
    cited_set = set(cited)
    precision = (
        len(expected_set.intersection(cited_set)) / len(cited_set)
        if cited_set
        else 0.0
    )
    recall = len(expected_set.intersection(cited_set)) / len(expected_set)
    return precision, recall


# 供 UI/文档引用的默认配置提示（不参与运行）。
DEFAULT_EVAL_NOTE = (
    "expected_doc_ids 用于检索/引用指标；expect_refusal 用于拒答判定；"
    "expected_terms 用于关键数值覆盖率。"
)
