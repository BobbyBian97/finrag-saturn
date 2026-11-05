from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from finrag_saturn.errors import StorageError
from finrag_saturn.models import ChunkDraft
from finrag_saturn.storage import Storage


def _draft(text: str, *, page: int | None = None) -> ChunkDraft:
    return ChunkDraft(text=text, page=page)


def _upsert(
    storage: Storage,
    *,
    source: str = "upload://doc.txt",
    content_hash: str = "hash-1",
    chunks: list[ChunkDraft] | None = None,
    embeddings: list[list[float]] | None = None,
    model: str | None = None,
    title: str = "测试文档",
):
    return storage.upsert_document(
        source_path=source,
        title=title,
        file_type="txt",
        content_hash=content_hash,
        size_bytes=128,
        metadata={"format": "text"},
        chunks=chunks or [_draft("营业收入为100亿元。", page=1)],
        embeddings=embeddings,
        embedding_model=model,
    )


def test_add_list_and_stats(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    document, changed = _upsert(storage, embeddings=[[1.0, 0.0]], model="m")
    assert changed is True
    assert document.id > 0
    assert document.chunk_count == 1
    assert storage.get_chunk_revision() == 1

    documents = storage.list_documents()
    assert len(documents) == 1
    assert documents[0].title == "测试文档"
    assert documents[0].chunk_count == 1

    stats = storage.stats()
    assert stats["documents"] == 1
    assert stats["chunks"] == 1
    assert stats["embeddings"] == 1
    assert stats["embedding_models"] == {"m": 1}


def test_embedding_roundtrip_and_normalization(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    _upsert(
        storage,
        chunks=[_draft("甲"), _draft("乙")],
        embeddings=[[3.0, 0.0], [0.0, 4.0]],
        model="m",
    )
    embeddings = storage.load_embeddings("m")
    assert len(embeddings) == 2
    vectors = sorted(embeddings.values(), key=lambda vector: vector[0], reverse=True)
    assert np.allclose(vectors[0], [1.0, 0.0])
    assert np.allclose(vectors[1], [0.0, 1.0])
    assert storage.load_embeddings("other") == {}


def test_same_content_is_noop(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    first, changed = _upsert(storage)
    second, changed_again = _upsert(storage)
    assert changed is True
    assert changed_again is False
    assert first.id == second.id
    assert storage.get_chunk_revision() == 1
    assert len(storage.list_chunks()) == 1


def test_replace_document_cascades_old_chunks(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    first, _ = _upsert(storage, embeddings=[[1.0, 0.0]], model="m")
    second, changed = _upsert(
        storage,
        content_hash="hash-2",
        chunks=[_draft("新的净利润为20亿元。")],
    )
    assert changed is True
    assert second.id == first.id
    chunks = storage.list_chunks()
    assert len(chunks) == 1
    assert chunks[0].text == "新的净利润为20亿元。"
    assert storage.load_embeddings("m") == {}
    assert storage.get_chunk_revision() == 2


def test_delete_document_cascades(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    document, _ = _upsert(storage, embeddings=[[1.0, 0.0]], model="m")
    assert storage.delete_document(document.id) is True
    assert storage.delete_document(document.id) is False
    assert storage.list_documents() == []
    assert storage.load_embeddings("m") == {}
    assert storage.get_chunk_revision() == 2


def test_find_document_by_source(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    document, _ = _upsert(storage, source="upload://a.txt")
    found = storage.find_document_by_source("upload://a.txt")
    assert found is not None
    assert found.id == document.id
    assert storage.find_document_by_source("upload://missing.txt") is None


def test_embedding_count_mismatch_rejected(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    with pytest.raises(StorageError):
        _upsert(storage, chunks=[_draft("甲")], embeddings=[[1.0], [2.0]], model="m")
    assert storage.list_documents() == []


def test_zero_vector_rejected(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    with pytest.raises(StorageError):
        _upsert(storage, embeddings=[[0.0, 0.0]], model="m")


def test_mixed_dimensions_rejected(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    with pytest.raises(StorageError):
        _upsert(
            storage,
            chunks=[_draft("甲"), _draft("乙")],
            embeddings=[[1.0, 0.0], [1.0, 0.0, 0.0]],
            model="m",
        )
