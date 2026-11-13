"""接入链路（F-01~F-03/F-09）：加载、切片、状态机、质量报告。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.parsers.csv import CsvLoader
from finrag_saturn.adapters.parsers.html import HtmlLoader
from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.text import TextLoader
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.exceptions import IngestError, UnsupportedFormatError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import AuditEvent, ChunkPolicy, DataLevel, ParseStatus

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
    "公司持续加大研发投入，研发费用占营业收入的比例为18%。"
)


def _registry() -> LoaderRegistry:
    registry = LoaderRegistry()
    for loader in (TextLoader(), CsvLoader(), HtmlLoader(), OfdLoader()):
        registry.register(loader)
    return registry


@pytest.fixture()
def store(tmp_path) -> SqliteStore:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    yield store
    store.close()


@pytest.fixture()
def service(store: SqliteStore) -> IngestService:
    return IngestService(
        loaders=_registry(),
        chunker=FixedWindowChunker(ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)),
        indexer=HybridIndex(store=store),
        store=store,
        audit_logger=store,
    )


def test_text_loader(tmp_path) -> None:
    path = tmp_path / "报告.txt"
    path.write_text(_TEXT, encoding="utf-8")
    doc = TextLoader().load(str(path))
    assert doc.title == "报告"
    assert doc.format == "txt"
    assert doc.meta["text"] == _TEXT
    assert doc.meta["blocks"][0]["text"] == _TEXT


def test_text_loader_gbk_fallback(tmp_path) -> None:
    path = tmp_path / "gbk.txt"
    path.write_bytes(_TEXT.encode("gbk"))
    doc = TextLoader().load(str(path))
    assert "营业收入12.5亿元" in doc.meta["text"]


def test_csv_loader_as_single_table_block(tmp_path) -> None:
    path = tmp_path / "财务数据.csv"
    path.write_text("科目,金额\n营业收入,12.5 亿元\n净利润,3.2 亿元\n", encoding="utf-8")
    doc = CsvLoader().load(str(path))
    blocks = doc.meta["blocks"]
    assert len(blocks) == 1
    assert blocks[0]["is_table"] is True
    assert "营业收入 | 12.5 亿元" in blocks[0]["text"]


def test_html_loader_extracts_title_and_tables(tmp_path) -> None:
    path = tmp_path / "公告.html"
    path.write_text(
        "<html><head><title>季度公告</title></head><body>"
        "<h1>经营情况</h1><p>营业收入增长。</p>"
        "<table><tr><th>科目</th><th>金额</th></tr>"
        "<tr><td>营业收入</td><td>12.5 亿元</td></tr></table>"
        "</body></html>",
        encoding="utf-8",
    )
    doc = HtmlLoader().load(str(path))
    assert doc.title == "季度公告"
    blocks = doc.meta["blocks"]
    assert any(block["is_table"] for block in blocks)
    assert any("营业收入增长" in block["text"] for block in blocks)


def test_registry_rejects_unknown_format() -> None:
    with pytest.raises(UnsupportedFormatError, match="已支持"):
        _registry().loader_for("exe")


def test_ingest_success_state_machine(tmp_path, service, store) -> None:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    doc_id = service.ingest(
        str(path), corpus_id="research", data_level=DataLevel.SENSITIVE, created_by="admin"
    )

    doc = store.get_document(doc_id)
    assert doc is not None
    assert doc.parse_status is ParseStatus.INDEXED
    assert doc.version == 1
    assert doc.data_level is DataLevel.SENSITIVE
    assert store.count_chunks("research") > 0
    actions = {event.action for event in store.query(limit=50)}
    assert "DOC_UPLOAD" in actions


def test_ingest_unknown_format_not_registered(service, store) -> None:
    with pytest.raises(UnsupportedFormatError):
        service.ingest("missing.ofd", corpus_id="research")
    assert store.count_documents() == 0


def test_ingest_empty_document_marks_failed(tmp_path, service, store) -> None:
    path = tmp_path / "空文件.txt"
    path.write_text("   ", encoding="utf-8")
    with pytest.raises(IngestError):
        service.ingest(str(path), corpus_id="research")

    docs = store.list_documents(corpus_id="research")
    assert len(docs) == 1
    assert docs[0].parse_status is ParseStatus.FAILED
    assert docs[0].meta["error_type"] == "IngestError"

    report = CorpusService(store=store, indexer=HybridIndex(store=store)).quality_report(
        "research"
    )
    assert report["by_status"]["failed"] == 1
    assert report["failure_reasons"]["IngestError"] == 1


def test_reingest_same_source_bumps_version(tmp_path, service, store) -> None:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    first_id = service.ingest(str(path), corpus_id="research")
    chunk_count = store.count_chunks("research")
    second_id = service.ingest(str(path), corpus_id="research")

    assert second_id == first_id
    doc = store.get_document(second_id)
    assert doc is not None and doc.version == 2
    assert store.count_chunks("research") == chunk_count


def test_audit_roundtrip_helpers(store) -> None:
    store.log(
        AuditEvent(
            id="e1",
            ts="2026-11-01T00:00:00+00:00",
            user_id="u1",
            action="QUERY",
            detail={"question": "q"},
        )
    )
    events = store.query(user_id="u1", action="QUERY")
    assert [event.id for event in events] == ["e1"]
    assert events[0].detail["question"] == "q"
    assert store.query(since="2026-12-01") == []
