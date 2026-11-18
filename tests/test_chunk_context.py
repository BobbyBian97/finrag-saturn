"""确定性上下文前缀（T-CTX-01..08）。"""
from __future__ import annotations

import json

from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.ingest.context import (
    PREFIX_MAX_CHARS,
    index_text,
    prefix_for,
    prompt_suffix,
)
from finrag_saturn.types import (
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
)

_ACCESS = AccessFilter(
    allowed_corpuses=frozenset({"research"}),
    allowed_levels=frozenset(DataLevel),
)


def _chunk(
    *,
    text: str = "证券公司应当建立客户管理制度。",
    anchor: dict | None = None,
    is_table: bool = False,
) -> Chunk:
    default_anchor = {
        "title": "2024年年度报告",
        "source_uri": "upload://abc",
        "format": "docx",
        "strategy_version": 2,
        "context_version": 1,
        "block_index": 7,
        "block_kind": "table" if is_table else "text",
        "section_path": ["第三章 业务规则", "第二节 客户管理"],
        "clause": "第十二条",
    }
    if anchor is not None:
        default_anchor = anchor
    return Chunk(
        id="c-0000",
        doc_id="d",
        seq=0,
        text=text,
        anchor=default_anchor,
        is_table=is_table,
    )


def test_text_prefix_contains_title_path_clause() -> None:
    chunk = _chunk()
    prefix = prefix_for(chunk)
    assert prefix
    assert len(prefix) <= PREFIX_MAX_CHARS
    assert "2024年年度报告" in prefix
    assert "第三章 业务规则" in prefix
    assert "第十二条" in prefix
    assert index_text(chunk) == f"【{prefix}】\n{chunk.text}"


def test_table_prefix_truncates_header_and_unit() -> None:
    header = "表头" + "甲" * 84
    chunk = _chunk(
        text="科目 | 金额\n营业收入 | 12.5",
        is_table=True,
        anchor={
            "title": "2024年报",
            "source_uri": "upload://x",
            "format": "csv",
            "strategy_version": 2,
            "context_version": 1,
            "table_header": header,
            "table_unit": "人民币元",
            "row_start": 5,
            "row_end": 9,
        },
    )
    prefix = prefix_for(chunk)
    assert len(prefix) <= PREFIX_MAX_CHARS
    assert f"表头:{header[:40]}…" in prefix
    assert "单位:人民币元" in prefix
    assert "行 5-9" in prefix


def test_table_prefix_strips_unit_label() -> None:
    chunk = _chunk(
        text="科目 | 金额\n营业收入 | 12.5",
        is_table=True,
        anchor={
            "title": "2024年报",
            "source_uri": "upload://x",
            "format": "csv",
            "strategy_version": 2,
            "context_version": 1,
            "table_header": "科目 | 金额",
            "table_unit": "（单位：人民币元）",
            "row_start": 5,
            "row_end": 9,
        },
    )
    prefix = prefix_for(chunk)
    assert "单位:人民币元" in prefix
    assert "单位:单位" not in prefix
    assert "单位:（单位" not in prefix


def test_table_prefix_omits_row_range_without_data_rows() -> None:
    # m-02：仅表头+单位的 anchor 不写行区间，前缀不得显示“行 0-0”。
    chunk = _chunk(
        text="科目 | 金额\n（单位：人民币元）",
        is_table=True,
        anchor={
            "title": "2024年报",
            "source_uri": "x",
            "format": "csv",
            "strategy_version": 2,
            "context_version": 1,
            "block_kind": "table",
            "table_header": "科目 | 金额",
            "table_unit": "（单位：人民币元）",
        },
    )
    prefix = prefix_for(chunk)
    assert "表头:科目 | 金额" in prefix
    assert "单位:人民币元" in prefix
    assert "行 " not in prefix


def test_table_prefix_ignores_legacy_zero_row_range() -> None:
    # m-02：旧 anchor 的 row_start=0/row_end=0 与非数据 span 均不再展示。
    chunk = _chunk(
        text="科目 | 金额\n（单位：人民币元）",
        is_table=True,
        anchor={
            "title": "2024年报",
            "source_uri": "x",
            "format": "csv",
            "strategy_version": 2,
            "context_version": 1,
            "block_kind": "table",
            "table_header": "科目 | 金额",
            "table_unit": "（单位：人民币元）",
            "row_start": 0,
            "row_end": 0,
            "data_char_start": 0,
            "data_char_end": 7,
        },
    )
    prefix = prefix_for(chunk)
    assert "行 0-0" not in prefix
    assert "行 " not in prefix


def test_prefix_is_deterministic() -> None:
    chunk = _chunk()
    assert prefix_for(chunk) == prefix_for(chunk)


def test_old_anchor_degrades_to_raw_text() -> None:
    chunk = _chunk(
        anchor={"title": "旧文档", "source_uri": "old.txt", "format": "txt"}
    )
    assert prefix_for(chunk) == ""
    assert index_text(chunk) == chunk.text
    assert prompt_suffix(chunk) == ""


def test_runtime_disable_overrides_context_version() -> None:
    chunk = _chunk()
    assert chunk.anchor["context_version"] == 1
    assert prefix_for(chunk, prefix_enabled=False) == ""
    assert index_text(chunk, prefix_enabled=False) == chunk.text
    assert prompt_suffix(chunk, prefix_enabled=False) == ""


def test_prefix_sanitizes_reference_like_text() -> None:
    chunk = _chunk(
        anchor={
            "title": "[1]年度报告",
            "source_uri": "x",
            "format": "txt",
            "strategy_version": 2,
            "context_version": 1,
        }
    )
    suffix = prompt_suffix(chunk)
    assert "[1]" not in suffix
    assert "（1）年度报告" in suffix


def test_table_desc_truncation_keeps_row_number_intact() -> None:
    # M6：desc 截断落在行号中间时回退到数字串起点。
    chunk = _chunk(
        text="科目 | 金额\n营业收入 | 12.5",
        is_table=True,
        anchor={
            "title": "T",
            "source_uri": "x",
            "format": "csv",
            "strategy_version": 2,
            "context_version": 1,
            "block_kind": "table",
            "table_header": "H" * 44,
            "row_start": 123456789012,
            "row_end": 123456789013,
        },
    )
    prefix = prefix_for(chunk)
    assert "123456789013" not in prefix
    assert not prefix[-1].isdigit()


def test_prefix_rebuilt_after_store_roundtrip(tmp_path) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    store.save_document(
        Document(
            id="d",
            corpus_id="research",
            title="年报",
            source_uri="a.docx",
            format="docx",
            data_level=DataLevel.INTERNAL,
        )
    )
    chunk = _chunk()
    store.save_chunks([chunk], corpus_id="research", data_level="internal")
    loaded = store.load_chunks()
    store.close()
    assert len(loaded) == 1
    assert prefix_for(loaded[0][0]) == prefix_for(chunk)


def test_hybrid_index_prefix_runtime_switch(tmp_path) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    store.save_document(
        Document(
            id="d",
            corpus_id="research",
            title="星河专有标题",
            source_uri="a.txt",
            format="txt",
            data_level=DataLevel.INTERNAL,
        )
    )
    chunk = _chunk(
        text="营业收入12.5亿元",
        anchor={
            "title": "星河专有标题",
            "source_uri": "a.txt",
            "format": "txt",
            "strategy_version": 2,
            "context_version": 1,
        },
    )
    on = HybridIndex(store=store, prefix_enabled=True)
    on.upsert([chunk])
    assert on.search_bm25("星河", top_k=3, access=_ACCESS)

    off = HybridIndex(store=store, prefix_enabled=False)
    assert off.search_bm25("星河", top_k=3, access=_ACCESS) == []
    store.close()


def test_anchor_json_sizes(tmp_path) -> None:
    chunk = _chunk()
    payload = json.dumps(chunk.anchor, ensure_ascii=False).encode("utf-8")
    assert len(payload) <= 2048
