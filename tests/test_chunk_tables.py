"""表格行组切分（T-TAB-01..09/11/12）。"""
from __future__ import annotations

import random

from finrag_saturn.adapters.parsers.common import table_text
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.context import prefix_for
from finrag_saturn.core.ingest.tables import plan_table, split_table
from finrag_saturn.types import ChunkPolicy, Document

_HEADER = "科目 | 2024年 | 2023年"


def _rows(count: int, *, start: int = 0) -> list[str]:
    return [
        f"项目{index:04d} | {1000000 + index} | {2000000 + index}"
        for index in range(start, start + count)
    ]


def _table_doc(text: str, *, policy: ChunkPolicy | None = None) -> Document:
    return Document(
        id="d",
        corpus_id="c",
        title="财报表格",
        source_uri="t.csv",
        format="csv",
        meta={
            "blocks": [
                {"text": text, "page": None, "section": None, "is_table": True}
            ]
        },
    )


def test_880_char_table_kept_whole() -> None:
    table = "科目 | 金额\n营业收入 | 12.5 亿元" * 40
    doc = _table_doc(table)
    chunks = FixedWindowChunker(
        ChunkPolicy(size=100, overlap=20)
    ).chunk(doc)
    assert len(chunks) == 1
    assert chunks[0].is_table is True
    assert chunks[0].text == table
    assert chunks[0].anchor["char_exact"] is True


def test_row_groups_size_rows_and_contiguity() -> None:
    rows = _rows(3000)
    text = _HEADER + "\n" + "\n".join(rows)
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) > 1
    assert all(len(piece.text) <= 1275 for piece in pieces)
    assert all(piece.text.splitlines()[0] == _HEADER for piece in pieces)
    assert pieces[0].row_start == 1
    assert pieces[-1].row_end == 3000
    for previous, current in zip(pieces, pieces[1:]):
        assert current.row_start == previous.row_end + 1


def test_unit_line_repeated_and_not_data() -> None:
    unit = "（单位：人民币元）"
    text = _HEADER + "\n" + unit + "\n" + "\n".join(_rows(200))
    plan = plan_table(text, max_chars=1275)
    assert plan is not None and plan.unit == unit
    assert unit not in plan.rows
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) > 1
    assert all(unit in piece.text for piece in pieces)
    assert all(piece.text.splitlines()[0] == _HEADER for piece in pieces)


def test_title_line_repeated_first() -> None:
    title = "合并资产负债表"
    text = title + "\n" + _HEADER + "\n" + "\n".join(_rows(100))
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) > 1
    for piece in pieces:
        lines = piece.text.splitlines()
        assert lines[0] == title
        assert lines[1] == _HEADER


def test_single_row_cell_split() -> None:
    header = "科目 | 金额"
    row = "超长科目名称 | " + "9" * 4000
    text = header + "\n" + row
    pieces = split_table(text, max_rows=40, max_chars=300)
    assert len(pieces) > 1
    assert all(piece.row_start == 1 and piece.row_end == 1 for piece in pieces)
    assert [piece.cell_part for piece in pieces] == list(
        range(1, len(pieces) + 1)
    )
    # 每片重复表头，数据行首列 label 重复（P1-9）。
    assert all(piece.text.splitlines()[0] == header for piece in pieces)
    assert all("超长科目名称 | " in piece.text for piece in pieces)
    assert all("cell_split" in piece.warnings for piece in pieces)


def test_char_spans_and_exactness() -> None:
    rows = _rows(100)
    text = _HEADER + "\n" + "\n".join(rows)
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) > 1
    for piece in pieces:
        assert (
            text[piece.char_start : piece.char_end].strip() == piece.text
        ) == piece.char_exact
        assert text[piece.data_char_start : piece.data_char_end].startswith(
            rows[piece.row_start - 1].split(" | ")[0]
        )
    assert pieces[0].char_exact is True
    assert pieces[1].char_exact is False


def test_cell_pipe_escaped() -> None:
    body = table_text([["a | b", "c"], ["1", "2"]])
    assert "a ｜ b | c" in body
    plan = plan_table(body)
    assert plan is not None
    assert "cell_sep_escaped" in plan.warnings
    pieces = split_table(body, max_rows=40, max_chars=1275)
    assert pieces and "cell_sep_escaped" in pieces[0].warnings


def test_header_truncated_uniformly() -> None:
    header = " | ".join(["列名称ABCDEFGHIJKLMNO"] * 5)
    text = header + "\n" + "\n".join(f"r{i} | 1 | 2 | 3 | 4" for i in range(30))
    pieces = split_table(text, max_rows=40, max_chars=100)
    assert len(pieces) > 1
    headers = {piece.text.splitlines()[0] for piece in pieces}
    assert len(headers) == 1
    assert all("header_truncated" in piece.warnings for piece in pieces)


def test_random_row_group_reconstruction() -> None:
    rng = random.Random(20261117)
    for _ in range(50):
        row_count = rng.randint(5, 30)
        header = " | ".join(f"列{i}" for i in range(rng.randint(2, 6)))
        rows = [
            " | ".join(
                f"值{rng.randint(0, 999)}" for _ in range(header.count(" | ") + 1)
            )
            for _ in range(row_count)
        ]
        text = header + "\n" + "\n".join(rows)
        pieces = split_table(text, max_rows=5, max_chars=200)
        rebuilt: list[str] = []
        for piece in pieces:
            lines = piece.text.splitlines()
            assert lines[0] == header
            rebuilt.extend(lines[1:])
        assert rebuilt == rows


def test_uncertain_plan_falls_back_to_window() -> None:
    # §4.6-12 / M1：表头前有未识别说明行时回退窗口，说明行不得丢失。
    text = (
        "关于公司财务状况的说明\n"
        + "2024年12月31日\n"
        + _HEADER
        + "\n"
        + "\n".join(_rows(100))
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=0, min_chunk_chars=0)
    ).chunk(_table_doc(text))
    assert len(chunks) > 1
    assert all(chunk.is_table for chunk in chunks)
    for chunk in chunks:
        assert "table_header" not in chunk.anchor
        assert "table_plan_uncertain" in chunk.anchor.get("warnings", [])
    assert "关于公司财务状况的说明" in "\n".join(
        chunk.text for chunk in chunks
    )


def test_long_label_row_stays_within_budget() -> None:
    # M2：首列 label 自身逼近预算时，整行窗口切分，每片仍 ≤ max_chars。
    header = "科目 | 金额"
    row = "L" * 250 + " | 12.5"
    pieces = split_table(header + "\n" + row, max_rows=40, max_chars=200)
    assert len(pieces) > 1
    assert all(len(piece.text) <= 200 for piece in pieces)
    assert all("cell_split" in piece.warnings for piece in pieces)
    rebuilt = "".join(
        piece.text.split("\n", 1)[1] for piece in pieces
    )
    assert rebuilt == row


def test_hard_cut_warning_survives_cap() -> None:
    # N2 / M4：warning 上限 3 条时 protected_token_hard_cut 不得被挤掉。
    text = "项目｜备注 | 金额\n名称 | " + "9" * 4000
    chunks = FixedWindowChunker(
        ChunkPolicy(
            size=200, overlap=0, min_chunk_chars=0, table_max_tokens=300
        )
    ).chunk(_table_doc(text))
    assert chunks
    warnings = chunks[0].anchor.get("warnings", [])
    assert "protected_token_hard_cut" in warnings
    assert len(warnings) <= 3


def test_header_unit_only_table_envelope_includes_unit() -> None:
    # M7：无数据行时 char 包络也必须覆盖单位行。
    # m-02：无数据行时不得伪造 row_start=0/row_end=0 或指向表头的 data span。
    text = "科目 | 金额\n（单位：人民币元）"
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) == 1
    piece = pieces[0]
    assert piece.unit_char_start is not None
    assert piece.unit_char_end is not None
    assert piece.row_start is None
    assert piece.row_end is None
    assert piece.data_char_start is None
    assert piece.data_char_end is None
    assert piece.char_start <= piece.unit_char_start
    assert piece.char_end >= piece.unit_char_end
    assert piece.char_exact is True


def test_header_unit_only_anchor_omits_row_fields_and_prefix() -> None:
    # m-02：仅表头+单位时 anchor 不写行区间/data span，前缀不显示“行 0-0”。
    text = "科目 | 金额\n（单位：人民币元）"
    chunks = FixedWindowChunker(ChunkPolicy()).chunk(_table_doc(text))
    assert len(chunks) == 1
    anchor = chunks[0].anchor
    assert anchor["table_header"] == "科目 | 金额"
    assert anchor["table_unit"] == "（单位：人民币元）"
    for key in ("row_start", "row_end", "data_char_start", "data_char_end"):
        assert key not in anchor
    # char 包络仍覆盖单位行（M7 行为不能回退）。
    assert anchor["char_start"] <= anchor["unit_char_start"]
    assert anchor["char_end"] >= anchor["unit_char_end"]
    prefix = prefix_for(chunks[0])
    assert "表头:科目 | 金额" in prefix
    assert "单位:人民币元" in prefix
    assert "行 " not in prefix
    assert "行 0-0" not in prefix


def test_two_row_header_triggers_uncertain_fallback() -> None:
    # M-04 / §4.6-12：第二行是表头续行（年份列名）时必须回退窗口。
    text = (
        "科目 | 金额 | 占比\n"
        "项目 | 2024年 | 2023年\n"
        "营业收入 | 12.5 | 10.0\n"
        "营业成本 | 8.0 | 7.0"
    )
    plan = plan_table(text, max_chars=1275)
    assert plan is not None
    assert "table_plan_uncertain" in plan.warnings
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=0, min_chunk_chars=0)
    ).chunk(_table_doc(text))
    assert len(chunks) == 1
    assert chunks[0].text == text
    assert "table_header" not in chunks[0].anchor
    assert "row_start" not in chunks[0].anchor
    assert "table_plan_uncertain" in chunks[0].anchor["warnings"]


def test_three_row_header_triggers_uncertain() -> None:
    # M-04：连续两行表头续行（含年份 + 纯文本列名）均应识别。
    text = (
        "科目 | 金额 | 占比\n"
        "项目 | 2024年 | 2023年\n"
        "类别 | 期末余额 | 期初余额\n"
        "营业收入 | 12.5 | 10.0\n"
        "营业成本 | 8.0 | 7.0"
    )
    plan = plan_table(text, max_chars=1275)
    assert plan is not None
    assert "table_plan_uncertain" in plan.warnings
    chunks = FixedWindowChunker(
        ChunkPolicy(size=300, overlap=0, min_chunk_chars=0)
    ).chunk(_table_doc(text))
    assert all(chunk.is_table for chunk in chunks)
    assert all("table_header" not in chunk.anchor for chunk in chunks)
    assert "项目 | 2024年 | 2023年" in "\n".join(
        chunk.text for chunk in chunks
    )


def test_in_table_unit_row_triggers_uncertain() -> None:
    # §4.6-12：单位行在数据区（含 1-2 单元格的“单位”行）时计划不确定。
    for unit_row in ("（单位：人民币元）", "金额单位 | 万元"):
        text = (
            _HEADER
            + "\n"
            + "\n".join(_rows(3))
            + "\n"
            + unit_row
            + "\n"
            + "\n".join(_rows(3, start=10))
        )
        plan = plan_table(text, max_chars=1275)
        assert plan is not None
        assert unit_row in plan.rows
        assert "table_plan_uncertain" in plan.warnings


def test_normal_text_and_number_rows_not_flagged_as_header() -> None:
    # 误报控制：文本列 + 数值列的普通数据行不得当表头续行。
    text = (
        "科目 | 金额 | 占比\n"
        "营业收入 | 12.5 | 10.0\n"
        "营业成本 | 8.0 | 7.0\n"
        "备注 | 无 | 无"
    )
    plan = plan_table(text, max_chars=1275)
    assert plan is not None
    assert "table_plan_uncertain" not in plan.warnings
    pieces = split_table(text, max_rows=40, max_chars=1275)
    assert len(pieces) == 1
    assert pieces[0].row_start == 1
    assert pieces[0].row_end == 3


def test_all_text_table_without_numbers_not_flagged() -> None:
    # 无任何数值、无年份/单位的纯文本表不触发多行表头。
    text = "姓名 | 部门\n张三 | 财务部\n李四 | 技术部"
    plan = plan_table(text, max_chars=1275)
    assert plan is not None
    assert "table_plan_uncertain" not in plan.warnings


def test_chunker_fallback_without_header_fields() -> None:
    # T-TAB-08：无 " | " 的单列表格走 window 兜底，anchor 无表头字段。
    text = "单一列内容。" * 300
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=20, min_chunk_chars=0)
    ).chunk(_table_doc(text))
    assert len(chunks) > 1
    assert all(chunk.is_table for chunk in chunks)
    for chunk in chunks:
        assert "table_header" not in chunk.anchor
        assert "row_start" not in chunk.anchor
        assert "table_plan_uncertain" in chunk.anchor.get("warnings", [])
