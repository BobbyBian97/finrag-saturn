from __future__ import annotations

from pathlib import Path

import pytest

from finrag_saturn.models import ChunkDraft
from finrag_saturn.retrieval import dense_search, rrf_fuse
from finrag_saturn.storage import Storage


def _add(
    storage: Storage,
    *,
    source: str,
    content_hash: str,
    text: str,
    vector: list[float],
    model: str = "m",
) -> None:
    storage.upsert_document(
        source_path=source,
        title=source,
        file_type="txt",
        content_hash=content_hash,
        size_bytes=10,
        metadata={},
        chunks=[ChunkDraft(text=text)],
        embeddings=[vector],
        embedding_model=model,
    )


def test_dense_search_orders_by_similarity(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    _add(storage, source="a", content_hash="a", text="alpha", vector=[1.0, 0.0])
    _add(storage, source="b", content_hash="b", text="beta", vector=[0.0, 1.0])
    chunks = {chunk.id: chunk for chunk in storage.list_chunks()}

    results = dense_search(storage, [1.0, 0.0], model="m", limit=5)
    assert len(results) == 2
    assert chunks[results[0][0]].text == "alpha"
    assert results[0][1] > results[1][1]

    reverse = dense_search(storage, [0.0, 2.0], model="m", limit=1)
    assert chunks[reverse[0][0]].text == "beta"


def test_dense_search_unknown_model_and_dimension_mismatch(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    _add(storage, source="a", content_hash="a", text="alpha", vector=[1.0, 0.0])
    assert dense_search(storage, [1.0, 0.0], model="other", limit=5) == []
    assert dense_search(storage, [1.0, 0.0, 0.0], model="m", limit=5) == []


def test_dense_search_zero_query(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "kb.db")
    _add(storage, source="a", content_hash="a", text="alpha", vector=[1.0, 0.0])
    assert dense_search(storage, [0.0, 0.0], model="m", limit=5) == []


def test_rrf_fusion_order() -> None:
    fused = rrf_fuse(
        [
            [(1, 10.0), (2, 9.0)],
            [(2, 0.9), (3, 0.8)],
        ],
        rrf_k=60,
        limit=3,
    )
    assert [chunk_id for chunk_id, _ in fused] == [2, 1, 3]
    assert fused[0][1] > fused[1][1] > fused[2][1]


def test_rrf_limit_and_validation() -> None:
    assert rrf_fuse([[(1, 1.0)]], rrf_k=60, limit=0) == []
    with pytest.raises(ValueError):
        rrf_fuse([[(1, 1.0)]], rrf_k=0, limit=1)
