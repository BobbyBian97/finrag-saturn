"""Protocol 契约：runtime_checkable 识别 + 桩抛 NotImplementedError。"""
from __future__ import annotations

import pytest

from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.pdf import PdfLoader
from finrag_saturn.core.exceptions import UnsupportedFormatError
from finrag_saturn.core.generation.refusal import RefusalPolicy
from finrag_saturn.core.protocols import Loader, Retriever
from finrag_saturn.core.retrieval.fusion import rrf_fuse
from finrag_saturn.types import RetrievalHit


class _DummyRetriever:
    """最小 Retriever 实现。"""

    def retrieve(self, query, *, top_k, access):
        return []


def test_runtime_checkable_protocols() -> None:
    assert isinstance(_DummyRetriever(), Retriever)
    assert isinstance(PdfLoader(), Loader)


def test_stubs_raise_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        PdfLoader().load("sample.pdf")
    with pytest.raises(NotImplementedError):
        RefusalPolicy().should_refuse("q", [])
    with pytest.raises(NotImplementedError):
        rrf_fuse([[RetrievalHit(chunk=None, score=1.0)]])  # type: ignore[arg-type]


def test_ofd_explicitly_unsupported() -> None:
    with pytest.raises(UnsupportedFormatError):
        OfdLoader().load("sample.ofd")
