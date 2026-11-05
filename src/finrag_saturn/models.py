"""Public data models used by FinRAG Saturn."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Document:
    """An ingested document stored in the local knowledge base."""

    id: int
    source_path: str
    title: str
    file_type: str
    content_hash: str
    size_bytes: int
    created_at: str
    updated_at: str
    chunk_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        if self.title:
            return self.title
        return self.source_path.rsplit("/", 1)[-1]


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """A chunk produced by the splitter, before it is persisted."""

    text: str
    heading: str | None = None
    page: int | None = None
    sheet: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Chunk:
    """A persisted chunk joined with its parent document fields."""

    id: int
    document_id: int
    chunk_index: int
    text: str
    heading: str | None
    page: int | None
    sheet: str | None
    row_start: int | None
    row_end: int | None
    metadata: dict[str, Any]
    source_path: str
    title: str

    @property
    def index_text(self) -> str:
        """Text used for BM25 and embedding; heading improves recall."""
        if self.heading:
            return f"{self.heading}\n{self.text}"
        return self.text


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A retrieval result with source metadata for citations."""

    chunk_id: int
    document_id: int
    text: str
    score: float
    rank: int
    source_path: str
    title: str
    page: int | None = None
    sheet: str | None = None
    row_start: int | None = None
    heading: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_chunk(cls, chunk: Chunk, *, score: float, rank: int) -> SearchHit:
        return cls(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            text=chunk.text,
            score=score,
            rank=rank,
            source_path=chunk.source_path,
            title=chunk.title,
            page=chunk.page,
            sheet=chunk.sheet,
            row_start=chunk.row_start,
            heading=chunk.heading,
            metadata=chunk.metadata,
        )


@dataclass(frozen=True, slots=True)
class Citation:
    """A source referenced by an answer."""

    number: int
    chunk_id: int
    title: str
    source_path: str
    snippet: str
    page: int | None = None
    sheet: str | None = None
    row_start: int | None = None


@dataclass(frozen=True, slots=True)
class Answer:
    """The result of a RAG question answering call."""

    text: str
    citations: list[Citation]
    hits: list[SearchHit]
    model: str | None = None
