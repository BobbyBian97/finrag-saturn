"""接入前切片审计（P0-6）：数值多重集、表头/覆盖告警与阻断语义。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.parsers.csv import CsvLoader
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import IngestError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.ingest.quality import (
    audit_chunks,
    numeric_multiset_from_rows,
)
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import ChunkPolicy, Document, ParseStatus

_CSV = "科目,金额\n营业收入,12.5\n净利润,3.2\n"


def _doc(text: str, *, is_table: bool = True) -> Document:
    block = {"text": text}
    if is_table:
        block["is_table"] = True
    return Document(
        id="d1",
        corpus_id="c1",
        title="测试文档",
        source_uri="t.csv",
        format="csv",
        meta={"blocks": [block], "text": text},
    )


def _chunks(text: str, *, is_table: bool = True):
    doc = _doc(text, is_table=is_table)
    chunker = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    )
    return doc, chunker.chunk(doc), chunker.policy


def test_numeric_normalizer_excludes_label_column_on_both_sides() -> None:
    numbers, labels = numeric_multiset_from_rows(
        ["2024 | 营业收入 | 12.5", "2023 | 净利润 | 3.2"]
    )
    assert numbers == {"12.5": 1, "3.2": 1}
    assert labels == {"2024": 1, "2023": 1}


def test_window_fallback_counts_first_cell_as_body() -> None:
    """回退窗口可能从行中间开始，首段不是标签列，不能排除其中数值。"""
    line = "正文提到第 191 页 |  | Level 2"
    strict, _ = numeric_multiset_from_rows([line])
    assert "191" not in strict
    relaxed, _ = numeric_multiset_from_rows([line], exclude_label=False)
    assert relaxed["191"] == 1


def test_audit_passes_for_table_with_repeated_header() -> None:
    text = "科目 | 2024年 | 2023年\n营业收入 | 100 | 90\n净利润 | 20 | 10"
    doc, chunks, policy = _chunks(text)
    audit = audit_chunks(doc, chunks, policy=policy)

    assert audit.numeric_multiset_ok is True
    assert audit.numeric_missing_count == 0
    assert audit.table_chunks == len(chunks)
    assert all(chunk.anchor.get("table_header") for chunk in chunks)
    assert audit.numeric_expected == 4


def test_audit_detects_missing_numeric() -> None:
    text = "科目 | 2024年 | 2023年\n营业收入 | 100 | 90\n净利润 | 20 | 10"
    doc, chunks, policy = _chunks(text)
    chunks[0].text = chunks[0].text.replace("100", "", 1)

    audit = audit_chunks(doc, chunks, policy=policy)
    assert audit.numeric_multiset_ok is False
    assert audit.numeric_missing_count == 1
    assert audit.missing_numeric == ["100"]
    assert any(w.startswith("numeric_missing") for w in audit.warnings)


def test_audit_warns_without_header_but_does_not_block() -> None:
    text = "单列数值\n100\n90"
    doc, chunks, policy = _chunks(text)
    audit = audit_chunks(doc, chunks, policy=policy)

    assert audit.tables_without_header == 1
    assert audit.numeric_multiset_ok is True
    assert any(w.startswith("table_header_missing") for w in audit.warnings)


@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    yield store
    store.close()


def _service(store: SqliteStore) -> IngestService:
    registry = LoaderRegistry()
    registry.register(CsvLoader())
    return IngestService(
        loaders=registry,
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=HybridIndex(store=store),
        store=store,
        audit_logger=store,
    )


def test_ingest_records_chunk_audit_and_quality_report(tmp_path, store) -> None:
    path = tmp_path / "财务数据.csv"
    path.write_text(_CSV, encoding="utf-8")
    service = _service(store)
    doc_id = service.ingest(str(path), corpus_id="research")

    doc = store.get_document(doc_id)
    assert doc is not None and doc.parse_status is ParseStatus.INDEXED
    assert doc.meta["chunk_audit"]["numeric_multiset_ok"] is True

    report = CorpusService(store=store, indexer=HybridIndex(store=store)).quality_report(
        "research"
    )
    quality = report["chunk_quality"]
    assert quality["audited_documents"] == 1
    assert quality["chunks"] > 0
    assert quality["numeric_failed_documents"] == 0
    assert quality["documents"][0]["document_id"] == doc_id


def test_audit_failure_keeps_old_chunks_on_reingest(
    tmp_path, store, monkeypatch
) -> None:
    path = tmp_path / "财务数据.csv"
    path.write_text(_CSV, encoding="utf-8")
    service = _service(store)
    doc_id = service.ingest(str(path), corpus_id="research")
    before = [chunk.text for chunk, _, _ in store.load_chunks()]

    original_chunk = service.chunker.chunk

    def tampered(doc, *, policy=None):
        chunks = original_chunk(doc, policy=policy)
        chunks[0].text = chunks[0].text.replace("12.5", "", 1)
        return chunks

    monkeypatch.setattr(service.chunker, "chunk", tampered)
    with pytest.raises(IngestError, match="数值完整性"):
        service.ingest(str(path), corpus_id="research")

    doc = store.get_document(doc_id)
    assert doc is not None
    assert doc.parse_status is ParseStatus.INDEXED
    assert doc.version == 1
    assert doc.meta["error_type"] == "ChunkAuditError"
    assert [chunk.text for chunk, _, _ in store.load_chunks()] == before
