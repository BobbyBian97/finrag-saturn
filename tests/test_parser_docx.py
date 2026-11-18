"""DOCX 解析器回归：条款块级 clause 种子不得被后续条款覆盖（m-1）。"""
from __future__ import annotations

import re

import docx

from finrag_saturn.adapters.parsers.docx import DocxLoader
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.types import ChunkPolicy

_CLAUSE_RE = re.compile(
    r"^第[一二三四五六七八九十百千零〇0-9]+条(?:之[一二三四五六七八九十]+)?"
)


def _chunks(loaded):  # noqa: ANN001, ANN202 - 测试内局部辅助
    return FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(loaded)


def _chunk_starting_with(chunks, prefix: str):  # noqa: ANN001, ANN202
    matches = [chunk for chunk in chunks if chunk.text.startswith(prefix)]
    assert len(matches) == 1, f"期望 1 个以 {prefix!r} 开头的 chunk，实际 {len(matches)}"
    return matches[0]


def _assert_block_clause_at_start(blocks) -> None:  # noqa: ANN001
    """含条款行的块必须以下一条款开头，块级 clause 不得被后续条款覆盖。

    表格块与表格后的条款延续块按设计继承所在条款，不要求以条款开头。
    """
    for block in blocks:
        clause = block.get("clause")
        if not clause or block.get("is_table"):
            continue
        lines = [line for line in block["text"].splitlines() if line.strip()]
        clause_lines = [line for line in lines if _CLAUSE_RE.match(line.strip())]
        if not clause_lines:
            continue
        assert clause_lines[0] == lines[0], (
            f"block clause={clause!r} 的首条款行不在块首：{lines[0][:30]!r}"
        )
        assert lines[0].startswith(clause), (
            f"block clause={clause!r} 与块首条款 {lines[0][:30]!r} 不一致"
        )


def test_docx_preamble_before_clauses_has_no_clause_seed(tmp_path) -> None:
    path = tmp_path / "科创板规定（征求意见稿）.docx"
    document = docx.Document()
    document.add_paragraph("附件1")
    document.add_paragraph("上海证券交易所科创板企业发行上市申报及推荐暂行规定")
    document.add_paragraph("（征求意见稿）")
    document.add_paragraph("为规范科创板企业发行上市申报及推荐工作，制定本规定。")
    document.add_paragraph("第一条 为了进一步明确科创板定位把握标准，制定本规定。")
    document.add_paragraph("第二条 科创板企业发行上市申报和推荐，应当基于科创属性要求。")
    document.add_paragraph("第十七条 本规定自发布之日起实施。")
    document.save(str(path))

    loaded = DocxLoader().load(str(path))
    blocks = loaded.meta["blocks"]

    # 前言独立成块且不带 clause；条款块以本条条款开头。
    preamble = blocks[0]
    assert preamble["text"].startswith("附件1")
    assert "clause" not in preamble
    _assert_block_clause_at_start(blocks)

    chunks = _chunks(loaded)
    first = chunks[0]
    assert first.text.startswith("附件1")
    assert "clause" not in first.anchor
    # 回归 m-1：前言 chunk 的 clause 曾被最后一条款“第十七条”覆盖。
    assert first.anchor.get("clause") != "第十七条"

    for clause in ("第一条", "第二条", "第十七条"):
        chunk = _chunk_starting_with(chunks, clause)
        assert chunk.anchor.get("clause") == clause
    assert all(
        not anchor_clause or anchor_clause in chunk.text
        for chunk in chunks
        for anchor_clause in [chunk.anchor.get("clause")]
    )


def test_docx_block_clause_not_overwritten_by_later_clause(tmp_path) -> None:
    path = tmp_path / "分节规则.docx"
    document = docx.Document()
    document.add_heading("第一章 总则", level=1)
    document.add_paragraph("第一条 为了规范公司行为，制定本办法。")
    document.add_paragraph("本条表格前的补充说明。")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "内容"
    document.add_paragraph("本条表格后的补充说明。")
    document.add_heading("第二章 附则", level=1)
    document.add_paragraph("本章的引导性说明。")
    document.add_paragraph("第二条 本办法自发布之日起施行。")
    document.save(str(path))

    loaded = DocxLoader().load(str(path))
    blocks = loaded.meta["blocks"]
    _assert_block_clause_at_start(blocks)

    # 表格沿用其所在条款；表格之后的正文仍是该条款的延续。
    table_block = next(block for block in blocks if block.get("is_table"))
    assert table_block.get("clause") == "第一条"
    carry_block = next(
        block
        for block in blocks
        if block["text"].startswith("本条表格后的补充说明。")
    )
    assert carry_block.get("clause") == "第一条"
    # 新章节的引导段落不得继承上一章的条款（第二章块无 clause）。
    chapter2_block = next(
        block for block in blocks if block["text"].startswith("第二章 附则")
    )
    assert "clause" not in chapter2_block

    chunks = _chunks(loaded)
    assert _chunk_starting_with(chunks, "项目 | 内容").anchor.get("clause") == "第一条"
    assert _chunk_starting_with(
        chunks, "本条表格后的补充说明。"
    ).anchor.get("clause") == "第一条"
    assert "clause" not in _chunk_starting_with(chunks, "第二章 附则").anchor
    assert _chunk_starting_with(chunks, "第二条").anchor.get("clause") == "第二条"
    assert "clause" not in _chunk_starting_with(chunks, "第一章 总则").anchor
