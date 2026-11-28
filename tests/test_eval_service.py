"""F-12 评测服务：检索/引用/拒答指标与运行档案。"""
from __future__ import annotations

import json

import pytest

from finrag_saturn.services.eval_service import EvalCase, EvalService
from finrag_saturn.types import (
    AccessFilter,
    Answer,
    Chunk,
    Citation,
    DataLevel,
    RetrievalHit,
    User,
)


class FakeAuthorizer:
    def access_filter(self, user: User) -> AccessFilter:
        return AccessFilter(
            allowed_corpuses=frozenset({"*"}),
            allowed_levels=frozenset(DataLevel),
        )


class FakeRetriever:
    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self.mapping = mapping
        self.calls: list[tuple[str, int]] = []

    def retrieve(self, query: str, *, top_k: int, access: AccessFilter):
        self.calls.append((query, top_k))
        return [
            RetrievalHit(
                chunk=Chunk(
                    id=f"{doc_id}-0000",
                    doc_id=doc_id,
                    seq=0,
                    text=f"{doc_id} 正文",
                ),
                score=1.0,
            )
            for doc_id in self.mapping.get(query, [])[:top_k]
        ]


class FakeQA:
    def __init__(self, answers: dict[str, Answer]) -> None:
        self.answers = answers

    def ask(self, question: str, user: User, *, persist_question: bool = True) -> Answer:
        return self.answers[question]


def _service(tmp_path, *, retriever, qa) -> EvalService:
    return EvalService(
        data_dir=str(tmp_path),
        qa=qa,
        retriever=retriever,
        authorizer=FakeAuthorizer(),
        top_k=3,
    )


def test_retrieval_metrics_and_run_persistence(tmp_path) -> None:
    service = _service(
        tmp_path,
        retriever=FakeRetriever({"q1": ["d2", "d1"], "q2": ["d1"]}),
        qa=FakeQA({}),
    )
    run = service.run(
        [
            EvalCase(question="q1", expected_doc_ids=("d1",)),
            EvalCase(question="q2", expected_doc_ids=("d3",)),
        ],
        mode="retrieval",
        top_k=2,
    )
    assert run["mode"] == "retrieval"
    assert run["metrics"]["hit_rate"] == 0.5
    assert run["metrics"]["mrr"] == 0.25
    assert run["metrics"]["recall"] == 0.5
    assert run["results"][0]["retrieved_doc_ids"] == ["d2", "d1"]

    listed = service.list_runs(limit=5)
    assert listed and listed[0]["id"] == run["id"]
    loaded = service.get_run(run["id"])
    assert loaded is not None and loaded["case_count"] == 2
    assert service.get_run("../etc/passwd") is None


def test_full_mode_citation_refusal_and_terms(tmp_path) -> None:
    answer = Answer(
        content="营业收入12.5亿元[1]。",
        citations=[Citation(doc_id="d1", title="三季报")],
        refused=False,
        latency_ms=12.0,
    )
    refused = Answer(content="未生成回答", refused=True, refusal_reason="low_score")
    service = _service(
        tmp_path,
        retriever=FakeRetriever({"q1": ["d1"], "q2": []}),
        qa=FakeQA({"q1": answer, "q2": refused}),
    )
    run = service.run(
        [
            EvalCase(
                question="q1",
                expected_doc_ids=("d1",),
                expect_refusal=False,
                expected_terms=("12.5亿元",),
            ),
            EvalCase(question="q2", expect_refusal=True),
        ],
        mode="full",
    )
    metrics = run["metrics"]
    assert metrics["refusal_accuracy"] == 1.0
    assert metrics["citation_precision"] == 1.0
    assert metrics["citation_recall"] == 1.0
    assert metrics["term_coverage"] == 1.0
    assert metrics["avg_latency_ms"] == 12.0
    assert run["results"][1]["refused"] is True


def test_run_rejects_empty_and_oversized_case_sets(tmp_path) -> None:
    service = _service(tmp_path, retriever=FakeRetriever({}), qa=FakeQA({}))
    with pytest.raises(ValueError, match="不能为空"):
        service.run([], mode="retrieval")
    with pytest.raises(ValueError, match="最多"):
        service.run(
            [EvalCase(question=f"q{i}") for i in range(201)],
            mode="retrieval",
        )
    with pytest.raises(ValueError, match="20"):
        service.run(
            [EvalCase(question=f"q{i}") for i in range(21)],
            mode="full",
        )


def test_run_survives_single_case_error(tmp_path) -> None:
    class BoomRetriever(FakeRetriever):
        def retrieve(self, query, *, top_k, access):
            raise RuntimeError("index down")

    service = _service(tmp_path, retriever=BoomRetriever({}), qa=FakeQA({}))
    run = service.run([EvalCase(question="q1")], mode="retrieval")
    assert run["metrics"]["error_count"] == 1
    assert "index down" in run["results"][0]["error"]
    # 档案仍可正常写入与读取。
    assert json.loads(
        (tmp_path / "eval" / "runs" / f"{run['id']}.json").read_text(
            encoding="utf-8"
        )
    )["id"] == run["id"]
