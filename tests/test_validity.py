"""R-06 文档有效期判定（纯函数）。"""
from __future__ import annotations

from datetime import date

from finrag_saturn.core.ingest.validity import (
    document_is_current,
    parse_iso_date,
)
from finrag_saturn.types import Document


def _doc(**kwargs) -> Document:
    return Document(
        id="d1",
        corpus_id="research",
        title="法规",
        source_uri="s",
        format="txt",
        **kwargs,
    )


def test_parse_iso_date_accepts_date_and_datetime() -> None:
    assert parse_iso_date("2026-11-28") == date(2026, 11, 28)
    assert parse_iso_date("2026-11-28T10:00:00+08:00") == date(2026, 11, 28)
    assert parse_iso_date("2026-11-28T10:00:00Z") == date(2026, 11, 28)
    assert parse_iso_date("") is None
    assert parse_iso_date("not-a-date") is None
    assert parse_iso_date(None) is None


def test_document_validity_boundaries() -> None:
    today = date(2026, 11, 28)
    assert document_is_current(_doc(), today=today)
    assert document_is_current(
        _doc(effective_date="2026-11-28", expiry_date="2026-11-28"),
        today=today,
    )
    assert not document_is_current(
        _doc(effective_date="2026-11-29"), today=today
    )
    assert not document_is_current(
        _doc(expiry_date="2026-11-27"), today=today
    )
    # 非法日期按“不限制”处理，不能因脏数据隐藏文档。
    assert document_is_current(
        _doc(effective_date="bad", expiry_date="also-bad"), today=today
    )
