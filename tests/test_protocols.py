"""Protocol 契约与一期桩边界（FRS-RA-003 5.1）。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.pdf import PdfLoader
from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.adapters.storage.minio import MinioStorage
from finrag_saturn.core.exceptions import UnsupportedFormatError
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker, SemanticChunker
from finrag_saturn.core.protocols import Loader, Retriever, StorageProvider
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.types import Chunk, ChunkPolicy, Document, RetrievalHit


class _DummyRetriever:
    """最小 Retriever 实现。"""

    def retrieve(self, query, *, top_k, access):
        return []


def _hit(chunk_id: str, score: float) -> RetrievalHit:
    return RetrievalHit(
        chunk=Chunk(id=chunk_id, doc_id="d1", seq=0, text=chunk_id), score=score
    )


def test_runtime_checkable_protocols() -> None:
    assert isinstance(_DummyRetriever(), Retriever)
    assert isinstance(PdfLoader(), Loader)


def test_ofd_explicitly_unsupported() -> None:
    with pytest.raises(UnsupportedFormatError):
        OfdLoader().load("sample.ofd")


def test_semantic_chunker_is_phase_two() -> None:
    doc = Document(id="d1", corpus_id="c", title="t", source_uri="s.txt", format="txt")
    with pytest.raises(NotImplementedError):
        SemanticChunker().chunk(doc)


def test_rerank_passthrough_without_provider() -> None:
    hits = [_hit("a", 0.9), _hit("b", 0.5), _hit("c", 0.1)]
    stage = RerankStage()
    assert stage.rerank("q", [], top_k=3) == []
    assert [hit.chunk.id for hit in stage.rerank("q", hits, top_k=2)] == ["a", "b"]


def test_chunker_window_and_overlap() -> None:
    text = "第一句话。" * 200
    doc = Document(
        id="d1",
        corpus_id="c",
        title="长文",
        source_uri="long.txt",
        format="txt",
        meta={"blocks": [{"text": text, "page": 1, "section": "一", "is_table": False}]},
    )
    policy = ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    chunks = FixedWindowChunker(policy).chunk(doc)

    assert len(chunks) > 1
    assert all(len(chunk.text) <= 200 for chunk in chunks)
    assert [chunk.seq for chunk in chunks] == list(range(len(chunks)))
    assert chunks[0].page == 1 and chunks[0].section == "一"
    assert chunks[0].anchor["title"] == "长文"


def test_chunker_keeps_table_whole() -> None:
    table = "科目 | 金额\n营业收入 | 12.5 亿元" * 40
    doc = Document(
        id="d1",
        corpus_id="c",
        title="财报表格",
        source_uri="t.csv",
        format="csv",
        meta={"blocks": [{"text": table, "page": None, "section": None, "is_table": True}]},
    )
    chunks = FixedWindowChunker(ChunkPolicy(size=100, overlap=20)).chunk(doc)
    assert len(chunks) == 1
    assert chunks[0].is_table is True
    assert chunks[0].text == table


class _IncompleteStorage:
    backend = "broken"

    def put(self, key, data, *, content_type=""):
        return None

    def open(self, key):
        return None

    def delete(self, key) -> None:
        return None

    def exists(self, key) -> bool:
        return False

    def check_ready(self) -> None:
        return None


def test_storage_provider_conformance(tmp_path) -> None:
    assert isinstance(LocalStorage(tmp_path / "objects"), StorageProvider)
    minio = MinioStorage(
        endpoint="http://127.0.0.1:9000",
        bucket="finrag",
        access_key="a",
        secret_key="s",
        client=object(),
    )
    assert isinstance(minio, StorageProvider)
    # 缺少 materialize 的实现不满足协议（防止只实现一半的适配器混入）。
    assert not isinstance(_IncompleteStorage(), StorageProvider)
