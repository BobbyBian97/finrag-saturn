"""接入链路（F-01~F-03/F-09）：加载、切片、状态机、质量报告。"""
from __future__ import annotations

import io
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from finrag_saturn.adapters.parsers.csv import CsvLoader
from finrag_saturn.adapters.parsers.docx import DocxLoader
from finrag_saturn.adapters.parsers.excel import ExcelLoader
from finrag_saturn.adapters.parsers.html import HtmlLoader
from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.text import TextLoader
from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import (
    IngestError,
    NotFoundError,
    ProviderError,
    UnsupportedFormatError,
    ValidationError,
)
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.formats import sanitize_filename
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.files_service import FilesService
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import (
    AuditEvent,
    ChunkPolicy,
    DataLevel,
    ParseStatus,
    StoredFile,
)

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


def test_html_layout_table_heading_and_metadata(tmp_path) -> None:
    path = tmp_path / "公告.html"
    path.write_text(
        "<html><head><title>公告</title></head><body>"
        "<table><tr><td><h2>关于推进普惠金融的通知</h2></td></tr></table>"
        "<table><tr><td><p>一、总体要求</p><p>正文内容。</p></td></tr></table>"
        "<h2>索 引 号：</h2><p>000014349/2023</p>"
        "</body></html>",
        encoding="utf-8",
    )
    doc = HtmlLoader().load(str(path))
    assert any(
        block.get("section_path", [])[-1:] == ["关于推进普惠金融的通知"]
        for block in doc.meta["blocks"]
    )
    assert all(
        "索引" not in "".join(block.get("section_path", []))
        for block in doc.meta["blocks"]
    )
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert any(chunk.anchor.get("section_path") for chunk in chunks)


def test_docx_toc_exit_keeps_short_body(tmp_path) -> None:
    import docx

    path = tmp_path / "规则.docx"
    document = docx.Document()
    document.add_paragraph("目   录")
    document.add_paragraph("第一章 总则 6")
    document.add_paragraph("本办法自发布之日起施行")
    document.add_paragraph("第一章 总则")
    document.add_paragraph("第一条 为规范公司行为，制定本办法。")
    document.save(str(path))

    doc = DocxLoader().load(str(path))
    texts = "\n".join(block["text"] for block in doc.meta["blocks"])
    assert "本办法自发布之日起施行" in texts
    assert doc.meta.get("skipped_toc_lines") == 2
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert any(
        chunk.anchor.get("section_path") == ["第一章 总则"] for chunk in chunks
    )
    assert all(
        not (
            len(path_) >= 2 and path_[-1] == path_[-2]
        )
        for chunk in chunks
        for path_ in [chunk.anchor.get("section_path", [])]
    )


def test_excel_loader_writes_sheet(tmp_path) -> None:
    from openpyxl import Workbook

    path = tmp_path / "净值.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "资产"
    sheet.append(["科目", "金额"])
    sheet.append(["货币资金", 100])
    workbook.save(str(path))

    doc = ExcelLoader().load(str(path))
    assert doc.meta["blocks"][0]["sheet"] == "资产"
    chunks = FixedWindowChunker(ChunkPolicy(min_chunk_chars=0)).chunk(doc)
    assert any(chunk.anchor.get("sheet") == "资产" for chunk in chunks)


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


def _file_service(
    store: SqliteStore, tmp_path, *, delete_on_document_delete: bool = False
) -> FilesService:
    return FilesService(
        store=store,
        storage=LocalStorage(tmp_path / "objects"),
        settings=Settings(
            data_dir=str(tmp_path / "data"),
            storage_delete_on_document_delete=delete_on_document_delete,
        ),
        temp_dir=tmp_path / "upload-tmp",
        audit_logger=store,
    )


def _file_ingest(store: SqliteStore, files: FilesService, tmp_path) -> IngestService:
    return IngestService(
        loaders=_registry(),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=HybridIndex(store=store),
        store=store,
        audit_logger=store,
        storage=files.storage,
        temp_dir=tmp_path / "ingest-tmp",
    )


def test_ingest_from_uploaded_file(tmp_path, store) -> None:
    files = _file_service(store, tmp_path)
    service = _file_ingest(store, files, tmp_path)
    uploaded = files.upload(
        filename="三季报.txt",
        content_type="text/plain",
        data=io.BytesIO(_TEXT.encode("utf-8")),
        created_by="admin",
    )
    doc_id = service.ingest(
        None,
        file_id=uploaded.record.id,
        corpus_id="research",
        data_level=DataLevel.SENSITIVE,
        created_by="admin",
        meta={"format": "csv", "remark": "保留"},
    )

    doc = store.get_document(doc_id)
    assert doc is not None
    assert doc.source_uri == f"upload://{uploaded.record.id}"
    assert doc.format == "txt"  # 忽略客户端 format，由 original_name 决定
    assert doc.title == "三季报"
    assert doc.file_id == uploaded.record.id
    assert doc.sha256 == uploaded.record.sha256
    assert doc.data_level is DataLevel.SENSITIVE
    assert doc.parse_status is ParseStatus.INDEXED
    assert doc.meta["remark"] == "保留"
    assert doc.meta.get("text")  # 解析结果仍在 meta 中
    assert store.count_chunks("research") > 0

    events = store.query(action="DOC_UPLOAD")
    assert events[0].detail["file_id"] == uploaded.record.id
    assert events[0].detail["sha256"] == uploaded.record.sha256
    assert not (tmp_path / "upload-tmp").exists() or not any(
        (tmp_path / "upload-tmp").iterdir()
    )


def test_ingest_from_file_version_and_corpus_split(tmp_path, store) -> None:
    files = _file_service(store, tmp_path)
    service = _file_ingest(store, files, tmp_path)
    uploaded = files.upload(
        filename="年报.md",
        content_type="text/markdown",
        data=io.BytesIO(_TEXT.encode("utf-8")),
        created_by="admin",
    )
    first = service.ingest(None, file_id=uploaded.record.id, corpus_id="research")
    chunk_count = store.count_chunks("research")
    second = service.ingest(None, file_id=uploaded.record.id, corpus_id="research")

    assert second == first
    doc = store.get_document(first)
    assert doc is not None and doc.version == 2
    assert store.count_chunks("research") == chunk_count

    other = service.ingest(None, file_id=uploaded.record.id, corpus_id="deal")
    assert other != first
    other_doc = store.get_document(other)
    assert other_doc is not None and other_doc.version == 1
    assert other_doc.file_id == uploaded.record.id


def test_ingest_file_requires_storage_or_record(tmp_path, service, store) -> None:
    with pytest.raises(ValidationError, match="未配置文件存储后端"):
        service.ingest(None, file_id="any", corpus_id="research")

    files = _file_service(store, tmp_path)
    file_service = _file_ingest(store, files, tmp_path)
    with pytest.raises(NotFoundError):
        file_service.ingest(None, file_id="missing", corpus_id="research")
    with pytest.raises(ValidationError, match="必须提供"):
        file_service.ingest(None, corpus_id="research")


def test_ingest_file_backend_mismatch(tmp_path, store) -> None:
    files = _file_service(store, tmp_path)
    service = _file_ingest(store, files, tmp_path)
    store.save_file(
        StoredFile(
            id="minio-old",
            sha256="d" * 64,
            storage_backend="minio",
            storage_key="finrag/dd/" + "d" * 64,
            original_name="旧对象.txt",
        )
    )
    with pytest.raises(ProviderError, match="请切回"):
        service.ingest(None, file_id="minio-old", corpus_id="research")


@pytest.mark.parametrize(
    "delete_flag,released", [(False, False), (True, True)]
)
def test_delete_document_file_release_policy(
    tmp_path, delete_flag: bool, released: bool
) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    try:
        files = _file_service(
            store, tmp_path, delete_on_document_delete=delete_flag
        )
        service = _file_ingest(store, files, tmp_path)
        uploaded = files.upload(
            filename="共享.txt",
            content_type="text/plain",
            data=io.BytesIO(_TEXT.encode("utf-8")),
            created_by="admin",
        )
        first = service.ingest(None, file_id=uploaded.record.id, corpus_id="research")
        second = service.ingest(None, file_id=uploaded.record.id, corpus_id="deal")
        corpus = CorpusService(
            store=store,
            indexer=HybridIndex(store=store),
            audit_logger=store,
            files=files,
        )
        corpus.delete_document(first, user_id="admin")
        # 仍被另一语料文档引用：无论配置如何都不得释放。
        assert store.get_file(uploaded.record.id) is not None
        assert files.storage.exists(uploaded.record.storage_key) is True

        corpus.delete_document(second, user_id="admin")
        if released:
            assert store.get_file(uploaded.record.id) is None
            assert files.storage.exists(uploaded.record.storage_key) is False
        else:
            assert store.get_file(uploaded.record.id) is not None
            assert files.storage.exists(uploaded.record.storage_key) is True

        events = store.query(action="DOC_DELETE")
        assert sorted(event.detail["file_deleted"] for event in events) == [
            False,
            released,
        ]
        assert all(event.detail["file_id"] == uploaded.record.id for event in events)
        assert all(event.detail["corpus_id"] in {"research", "deal"} for event in events)
    finally:
        store.close()


class _MinioLikeStorage:
    """模拟 MinIO materialize：下载到 dest_dir/<uuid>/<原始文件名>，退出即清理。"""

    backend = "minio"

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def put(self, key, data, *, content_type=""):
        self.payload = data.read()

    def exists(self, key) -> bool:
        return True

    @contextmanager
    def materialize(self, key, dest_dir, *, filename=None):
        target_dir = Path(dest_dir) / uuid.uuid4().hex
        target = target_dir / sanitize_filename(filename or Path(key).name)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.payload)
            yield target
        finally:
            shutil.rmtree(target_dir, ignore_errors=True)


@pytest.mark.parametrize("backend", ["local", "minio"])
def test_file_ingest_meta_filename_is_original_name(
    tmp_path, store, backend: str
) -> None:
    """Local 哈希名路径与 MinIO 原始名副本都必须把 meta filename 统一为原始文件名。"""
    payload = _TEXT.encode("utf-8")
    storage = (
        LocalStorage(tmp_path / "objects")
        if backend == "local"
        else _MinioLikeStorage(payload)
    )
    files = FilesService(
        store=store,
        storage=storage,  # type: ignore[arg-type]
        settings=Settings(data_dir=str(tmp_path / "data")),
        temp_dir=tmp_path / "upload-tmp",
    )
    uploaded = files.upload(
        filename="季报 摘要.txt",
        content_type="text/plain",
        data=io.BytesIO(payload),
        created_by="admin",
    )
    service = IngestService(
        loaders=_registry(),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=HybridIndex(store=store),
        store=store,
        storage=storage,  # type: ignore[arg-type]
        temp_dir=tmp_path / "ingest-tmp",
    )
    doc_id = service.ingest(None, file_id=uploaded.record.id, corpus_id="research")
    doc = store.get_document(doc_id)
    assert doc is not None
    assert doc.meta["filename"] == "季报 摘要.txt"


def test_server_path_ingest_meta_filename_keeps_basename(tmp_path, store) -> None:
    path = tmp_path / "服务器 报告.txt"
    path.write_text(_TEXT, encoding="utf-8")
    service = IngestService(
        loaders=_registry(),
        chunker=FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ),
        indexer=HybridIndex(store=store),
        store=store,
    )
    doc_id = service.ingest(str(path), corpus_id="research")
    doc = store.get_document(doc_id)
    assert doc is not None
    assert doc.meta["filename"] == "服务器 报告.txt"
