"""生成端预算（P0-5）：候选装入、窗口去重与引用编号对齐。"""
from __future__ import annotations

from finrag_saturn.core.generation.budget import (
    dedup_overlap,
    fit_context,
    fit_hits,
)
from finrag_saturn.core.generation.citations import CitationBuilder
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.types import (
    Answer,
    Chunk,
    RetrievalHit,
    User,
)


def _window_hit(
    text: str,
    *,
    chunk_id: str,
    start: int,
    end: int,
    block: int = 0,
    doc: str = "d1",
) -> RetrievalHit:
    return RetrievalHit(
        chunk=Chunk(
            id=chunk_id,
            doc_id=doc,
            seq=start,
            text=text,
            anchor={
                "strategy_version": 2,
                "block_index": block,
                "char_start": start,
                "char_end": end,
                "char_exact": True,
                "section_path": ["第一章"],
                "title": "测试文档",
            },
        ),
        score=1.0,
    )


def _plain_hit(text: str, *, chunk_id: str = "a") -> RetrievalHit:
    return RetrievalHit(
        chunk=Chunk(
            id=chunk_id,
            doc_id="d1",
            seq=0,
            text=text,
            anchor={"title": "测试文档"},
        ),
        score=1.0,
    )


def test_fit_hits_respects_budget_and_keeps_at_least_one() -> None:
    hits = [_plain_hit("甲" * 100, chunk_id=f"h{i}") for i in range(3)]
    selected = fit_hits(hits, max_chars=230, prefix_enabled=False)
    assert len(selected) == 2

    oversized = fit_hits(hits, max_chars=50, prefix_enabled=False)
    assert len(oversized) == 1

    fitted = fit_context(hits, max_chars=50, prefix_enabled=False)
    assert len(fitted.hits) == 1 and fitted.clipped == 1
    assert len(fitted.render_texts[0]) <= 42
    assert fitted.render_texts[0].endswith("…")


def test_dedup_overlap_trims_only_adjacent_same_window() -> None:
    source = "0123456789" * 20
    prev = _window_hit(source[:100], chunk_id="p", start=0, end=100)
    cur = _window_hit(source[60:160], chunk_id="c", start=60, end=160)
    texts = dedup_overlap([prev, cur])
    assert texts[0] == source[:100]
    assert texts[1] == source[100:160]

    other_block = _window_hit(
        source[60:160], chunk_id="o", start=60, end=160, block=1
    )
    assert dedup_overlap([prev, other_block])[1] == source[60:160]


def test_fit_context_uses_deduped_text_for_budget() -> None:
    source = "0123456789" * 20
    prev = _window_hit(source[:100], chunk_id="p", start=0, end=100)
    cur = _window_hit(source[60:160], chunk_id="c", start=60, end=160)
    fitted = fit_context(
        [prev, cur], max_chars=100 + 60 + 16, prefix_enabled=False
    )
    assert len(fitted.hits) == 2
    assert fitted.render_texts[1] == source[100:160]


def test_citation_snippet_skips_table_scaffolding() -> None:
    chunk = Chunk(
        id="t",
        doc_id="d1",
        seq=0,
        text=(
            "资产负债表\n科目 | 金额\n单位：元\n营业收入 | 12.5\n净利润 | 3.2"
        ),
        is_table=True,
        anchor={
            "title": "测试文档",
            "table_title": "资产负债表",
            "table_header": "科目 | 金额",
            "table_unit": "单位：元",
        },
    )
    citation = CitationBuilder().build([RetrievalHit(chunk=chunk, score=1.0)])[0]
    assert citation.snippet == "营业收入 | 12.5 净利润 | 3.2"
    assert "资产负债表" not in citation.snippet
    assert "科目 | 金额" not in citation.snippet


class _FakeChat:
    def __init__(self, reply: str = "答复[1]") -> None:
        self.reply = reply
        self.calls: list[list] = []

    def chat(self, messages, *, stream: bool = False):
        self.calls.append(list(messages))
        return self.reply


def test_generator_budget_truncates_render_not_citation() -> None:
    from finrag_saturn.core.generation.answer import GroundedGenerator

    text = "营业收入" + "12.5" * 120
    chat = _FakeChat()
    generator = GroundedGenerator(
        chat=chat, prefix_enabled=False, max_context_chars=60
    )
    answer = generator.generate("q", [_plain_hit(text)])

    prompt = chat.calls[0][-1].content
    assert "…" in prompt
    assert "营业收入" in prompt
    # 引用仍取原 chunk，不能被提示词截断影响。
    assert answer.citations[0].snippet.startswith("营业收入12.5")
    assert "…" not in answer.citations[0].snippet


class _RecordingGenerator:
    def __init__(self) -> None:
        self.seen: list[RetrievalHit] = []

    def generate(self, question, hits, history=None) -> Answer:
        self.seen = list(hits)
        return Answer(content="ok")


class _FixedRetriever:
    def __init__(self, hits: list[RetrievalHit]) -> None:
        self.hits = hits

    def retrieve(self, query, *, top_k, access):
        return self.hits[:top_k]


def test_pipeline_applies_budget_before_generator() -> None:
    generator = _RecordingGenerator()
    pipeline = QAPipeline(
        authorizer=RoleBasedAuthorizer(),
        retriever=_FixedRetriever(
            [_plain_hit("甲" * 100, chunk_id=f"h{i}") for i in range(3)]
        ),
        generator=generator,
        top_k=3,
        max_context_chars=120,
        context_prefix_enabled=False,
    )
    pipeline.ask("q", User(id="u", username="u", role="sysadmin"))
    assert len(generator.seen) == 1
