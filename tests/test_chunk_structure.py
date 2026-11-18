"""结构切分、合并与 anchor 契约（T-CHK-01..07/09/10）。"""
from __future__ import annotations

import json

from finrag_saturn.core.ingest.chunkers import (
    FixedWindowChunker,
    _Draft,
    _finalize_anchor,
    _merge_fragments,
)
from finrag_saturn.core.ingest.context import index_text, prefix_for
from finrag_saturn.core.ingest.tokens import effective_chars
from finrag_saturn.types import ChunkPolicy, Document


def _json_size(anchor: dict) -> int:
    return len(
        json.dumps(
            anchor, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )


def _doc(*blocks: dict) -> Document:
    return Document(
        id="d",
        corpus_id="c",
        title="测试文档",
        source_uri="t.txt",
        format="txt",
        meta={"blocks": list(blocks)},
    )


def _text_block(text: str, **extra) -> dict:
    block = {"text": text, "page": None, "section": None, "is_table": False}
    block.update(extra)
    return block


def test_clause_boundaries_prevent_merge() -> None:
    doc = _doc(_text_block("第一条 短句一。\n第二条 短句二。"))
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=50)
    ).chunk(doc)
    assert len(chunks) == 2
    assert [chunk.anchor["clause"] for chunk in chunks] == ["第一条", "第二条"]


def test_short_fragments_across_blocks_do_not_merge() -> None:
    # M-02：block_index/char span/fragment_spans 都是块内坐标，跨块不得合并。
    doc = _doc(
        _text_block("第一条 短句一。", page=1, clause="第一条"),
        _text_block("短句二。", page=1, clause="第一条"),
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=50)
    ).chunk(doc)
    assert len(chunks) == 2
    assert [chunk.anchor["block_index"] for chunk in chunks] == [0, 1]
    for chunk in chunks:
        assert "fragment_spans" not in chunk.anchor
        assert chunk.anchor["char_exact"] is True
        assert chunk.text in ("第一条 短句一。", "短句二。")


def test_short_fragments_same_block_still_merge() -> None:
    # 同块内多片段仍可合并；每个 span 与 char 包络必须落在该块内。
    source = "短句。" * 100
    doc = _doc(_text_block(source))
    chunks = FixedWindowChunker(
        ChunkPolicy(size=20, overlap=0, min_chunk_chars=50)
    ).chunk(doc)
    merged = [chunk for chunk in chunks if chunk.anchor.get("fragment_spans")]
    assert merged
    for chunk in merged:
        anchor = chunk.anchor
        assert anchor["block_index"] == 0
        assert anchor["char_exact"] is False
        assert 0 <= anchor["char_start"] < anchor["char_end"] <= len(source)
        spans = anchor["fragment_spans"]
        assert len(spans) >= 2
        previous_end = 0
        for start, end in spans:
            assert 0 <= start < end <= len(source)
            assert anchor["char_start"] <= start < end <= anchor["char_end"]
            assert start >= previous_end
            previous_end = end


def test_table_never_merges_with_text() -> None:
    table = "科目 | 金额\n营业收入 | 12.5"
    doc = _doc(
        {"text": table, "page": None, "section": None, "is_table": True},
        _text_block("短句。"),
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=50)
    ).chunk(doc)
    assert len(chunks) == 2
    assert chunks[0].is_table is True
    assert chunks[1].is_table is False


def test_overlap_stays_inside_section() -> None:
    body_one = "正文内容。" * 40
    body_two = "业务内容。" * 40
    doc = _doc(
        _text_block(
            f"第一章 总则\n{body_one}\n第二章 业务规则\n{body_two}"
        )
    )
    policy = ChunkPolicy(size=100, overlap=20, min_chunk_chars=0)
    chunks = FixedWindowChunker(policy).chunk(doc)
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 100 for chunk in chunks)
    second_section = [
        chunk
        for chunk in chunks
        if chunk.anchor.get("section_path", [])[-1:] == ["第二章 业务规则"]
    ]
    assert second_section
    assert second_section[0].text.startswith("第二章 业务规则")
    for chunk in chunks:
        if chunk.anchor.get("section_path", [])[-1:] == ["第一章 总则"]:
            assert "第二章" not in chunk.text


def test_text_anchor_reproduces_source() -> None:
    source = "第一章 总则\n第一条 正文内容。"
    doc = _doc(_text_block(source))
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    ).chunk(doc)
    assert chunks
    for chunk in chunks:
        anchor = chunk.anchor
        assert anchor["strategy_version"] == 2
        assert anchor["block_index"] == 0
        assert anchor["block_kind"] == "text"
        assert anchor["char_exact"] is True
        assert source[anchor["char_start"] : anchor["char_end"]].strip() == (
            chunk.text
        )


def test_table_anchor_spans_and_exactness() -> None:
    header = "科目 | 2024年 | 2023年"
    rows = [
        f"项目{index:04d} | {1000000 + index} | {2000000 + index}"
        for index in range(100)
    ]
    source = header + "\n" + "\n".join(rows)
    doc = _doc(
        {"text": source, "page": None, "section": None, "is_table": True}
    )
    chunks = FixedWindowChunker().chunk(doc)
    assert len(chunks) > 1
    flags = []
    for chunk in chunks:
        anchor = chunk.anchor
        assert anchor["block_kind"] == "table"
        assert anchor["table_header"] == header
        assert anchor["data_char_start"] <= anchor["data_char_end"]
        assert source[anchor["data_char_start"] : anchor["data_char_end"]].startswith(
            "项目"
        )
        assert (
            source[anchor["char_start"] : anchor["char_end"]].strip()
            == chunk.text
        ) == anchor["char_exact"]
        flags.append(anchor["char_exact"])
    assert flags[0] is True
    assert any(flag is False for flag in flags)


def test_merge_fragment_spans_capped_same_block() -> None:
    # 同块内片段合并仍受 8 个 fragment span 上限约束。
    drafts = [
        _Draft(
            text=f"短句{index}。",
            page=1,
            section=None,
            section_path=(),
            clause="第一条",
            is_table=False,
            block_index=0,
            char_start=index * 4,
            char_end=index * 4 + 4,
        )
        for index in range(10)
    ]
    merged = _merge_fragments(
        drafts, ChunkPolicy(size=800, overlap=0, min_chunk_chars=50), 1000
    )
    assert len(merged) == 1
    draft = merged[0]
    assert draft.block_index == 0
    assert draft.char_start == 0
    assert draft.char_end == 40
    assert draft.char_exact is False
    assert len(draft.fragment_spans) == 8
    assert "fragments_truncated" in draft.warnings
    assert draft.text.count("\n") == 9
    assert all(
        draft.char_start <= start < end <= draft.char_end
        for start, end in draft.fragment_spans
    )


def test_anchor_json_size_and_hard_cap() -> None:
    long_text = "正文内容。" * 2000
    doc = _doc(_text_block(long_text))
    chunks = FixedWindowChunker().chunk(doc)
    assert chunks
    for chunk in chunks:
        assert _json_size(chunk.anchor) <= 2048

    oversized = {
        "title": "题" * 5000,
        "source_uri": "s" * 5000,
        "table_header": "表" * 5000,
        "warnings": ["w1"],
    }
    finalized = _finalize_anchor(oversized)
    assert _json_size(finalized) <= 2048
    assert "anchor_truncated" in finalized["warnings"]
    assert len(finalized["warnings"]) <= 3


def _anchor_at_size(target: int) -> dict:
    """构造紧凑 JSON 序列化恰好 target 字节的 anchor（title 用于调长）。"""
    anchor = {
        "title": "",
        "source_uri": "u" * 50,
        "format": "txt",
        "strategy_version": 2,
        "block_index": 0,
        "block_kind": "text",
        "char_start": 0,
        "char_end": 10,
        "char_exact": False,
        "warnings": ["protected_token_hard_cut"],
    }
    pad = target - _json_size(anchor)
    assert pad >= 0
    anchor["title"] = "x" * pad
    assert _json_size(anchor) == target
    return anchor


def test_finalize_anchor_boundary_2047_2048_unchanged() -> None:
    # M-01：恰好 2047/2048B 不触发截断，也不得凭空追加 warning。
    for target in (2047, 2048):
        finalized = _finalize_anchor(_anchor_at_size(target))
        assert _json_size(finalized) == target
        assert "anchor_truncated" not in finalized["warnings"]


def test_finalize_anchor_over_budget_counts_warning() -> None:
    # M-01：2055B 输入旧实现截断后追加 anchor_truncated 会到 2049B；
    # 新契约要求 warning 与字段共用预算，最终严格 ≤2048B。
    finalized = _finalize_anchor(_anchor_at_size(2055))
    assert _json_size(finalized) <= 2048
    assert finalized["warnings"][-1] == "anchor_truncated"
    assert len(finalized["warnings"]) <= 3


def test_extreme_table_anchor_stays_within_hard_cap() -> None:
    # M-01 极值构造（复核探针）：title=80 汉字、source_uri=300 汉字、
    # section_path 4×40、clause/sheet=40、format=40。pad=76 时旧实现
    # 追加 anchor_truncated 后为 2079B；pad=240 时 table_header 达 200。
    for pad in (76, 240):
        header = "科目 | 金额 | " + "甲" * pad
        table = header + "\n" + "\n".join(
            f"项目{index:04d} | {1000000 + index} | {2000000 + index}"
            for index in range(5)
        )
        doc = Document(
            id="d",
            corpus_id="c",
            title="题" * 80,
            source_uri="上" * 300,
            format="x" * 40,
            meta={
                "blocks": [
                    {
                        "text": table,
                        "page": None,
                        "section": None,
                        "is_table": True,
                        "section_path": ["第" + "一" * 39] * 4,
                        "clause": "第" + "二" * 39,
                        "sheet": "表" * 40,
                    }
                ]
            },
        )
        chunks = FixedWindowChunker(
            ChunkPolicy(min_chunk_chars=0)
        ).chunk(doc)
        assert chunks
        for chunk in chunks:
            anchor = chunk.anchor
            assert _json_size(anchor) <= 2048
            assert "anchor_truncated" in anchor["warnings"]
            assert len(anchor["warnings"]) <= 3


def test_long_format_capped_in_anchor() -> None:
    # M5：format 不得无限进入 anchor，序列化后必须 ≤2048B。
    doc = Document(
        id="d",
        corpus_id="c",
        title="标题",
        source_uri="s.txt",
        format="x" * 5000,
        meta={"blocks": [_text_block("正文内容。")]},
    )
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert chunks
    anchor = chunks[0].anchor
    assert len(anchor["format"]) <= 40
    payload = json.dumps(
        anchor, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert len(payload) <= 2048


def test_table_anchor_keeps_deepest_section_path() -> None:
    # M8：>4 层路径保留最深 4 层（最近章节），不能只留浅层。
    doc = Document(
        id="d",
        corpus_id="c",
        title="表格文档",
        source_uri="t.csv",
        format="csv",
        meta={
            "blocks": [
                {
                    "text": "科目 | 金额\n营业收入 | 12.5",
                    "page": None,
                    "section": None,
                    "section_path": [
                        "第一章 总则",
                        "第一节 范围",
                        "一、总体要求",
                        "（一）适用情形",
                        "1.1 具体规则",
                    ],
                    "is_table": True,
                }
            ]
        },
    )
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert chunks
    assert chunks[0].anchor["section_path"] == [
        "第一节 范围",
        "一、总体要求",
        "（一）适用情形",
        "1.1 具体规则",
    ]


def test_parser_section_path_heading_not_duplicated() -> None:
    # 解析器已写 section_path 且块文本保留标题行时，chunker 不得重复追加。
    doc = _doc(
        _text_block(
            "第一节 交易场所\n本所提供交易场所及设施。",
            section_path=["第二章 交易市场", "第一节 交易场所"],
            section="第一节 交易场所",
        )
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    ).chunk(doc)
    assert chunks
    assert chunks[0].anchor["section_path"] == [
        "第二章 交易市场",
        "第一节 交易场所",
    ]


def test_running_state_does_not_leak_across_documents() -> None:
    # T-CHK-09：同一 chunker 连续处理两篇文档，第二篇不得继承第一篇路径。
    chunker = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    )
    doc_a = _doc(
        _text_block(
            "第一章 总则\n第一条 正文内容。\n第三章 业务规则", page=1
        )
    )
    doc_b = Document(
        id="d2",
        corpus_id="c",
        title="第二篇",
        source_uri="b.txt",
        format="txt",
        meta={"blocks": [_text_block("本文件仅描述风险事项。")]},
    )
    chunker.chunk(doc_a)
    chunks_b = chunker.chunk(doc_b)
    assert chunks_b
    assert chunks_b[0].anchor.get("section_path", []) == []
    assert chunks_b[0].section is None


def test_keep_table_whole_false_uses_window() -> None:
    header = "科目 | 金额"
    source = header + "\n" + "\n".join(
        f"项目{index:04d} | {1000000 + index}" for index in range(50)
    )
    doc = _doc(
        {"text": source, "page": None, "section": None, "is_table": True}
    )
    policy = ChunkPolicy(
        size=200, overlap=40, min_chunk_chars=0, keep_table_whole=False
    )
    chunks = FixedWindowChunker(policy).chunk(doc)
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 200 for chunk in chunks)
    for chunk in chunks:
        assert chunk.is_table is True
        assert "table_header" not in chunk.anchor
        assert "row_start" not in chunk.anchor
        assert "data_char_start" not in chunk.anchor


def test_keep_table_whole_false_respects_token_budget() -> None:
    # m-07：回退窗口必须受 token 预算约束，不能回退到 policy.size。
    source = "科目 | 金额\n营业收入 | 12.5 亿元" * 40
    doc = _doc(
        {"text": source, "page": None, "section": None, "is_table": True}
    )
    policy = ChunkPolicy(
        size=800,
        overlap=120,
        max_tokens=64,
        context_prefix_enable=False,
        keep_table_whole=False,
    )
    chunks = FixedWindowChunker(policy).chunk(doc)
    assert len(chunks) > 1
    budget = effective_chars(
        policy.max_tokens,
        chars_per_token=policy.chars_per_token,
        safety=policy.token_safety,
    )
    assert budget == 64
    assert max(len(chunk.text) for chunk in chunks) <= budget
    assert all(chunk.is_table for chunk in chunks)


def test_empty_prefix_omits_context_version() -> None:
    # m-06：无 title/section_path/clause 时前缀为空，不得写 context_version=1。
    doc = Document(
        id="d",
        corpus_id="c",
        title="",
        source_uri="",
        format="txt",
        meta={"blocks": [_text_block("正文内容。")]},
    )
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert chunks
    anchor = chunks[0].anchor
    assert "context_version" not in anchor
    assert prefix_for(chunks[0]) == ""
    assert index_text(chunks[0]) == chunks[0].text


def test_empty_title_section_path_prefix_keeps_context_version() -> None:
    # 空 title 但 section_path 非空时前缀仍然生成，context_version 保留。
    doc = Document(
        id="d",
        corpus_id="c",
        title="",
        source_uri="t.txt",
        format="txt",
        meta={
            "blocks": [
                _text_block(
                    "正文内容。",
                    section_path=["第一章 总则"],
                    section="第一章 总则",
                )
            ]
        },
    )
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert chunks
    assert chunks[0].anchor["context_version"] == 1
    assert prefix_for(chunks[0]) == "第一章 总则"
