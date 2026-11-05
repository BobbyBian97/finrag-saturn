"""Loader interfaces and normalized loader output."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class LoadedSegment:
    """A logical unit such as a PDF page, Markdown section, or table row."""

    text: str
    heading: str | None = None
    page: int | None = None
    sheet: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LoadedDocument:
    """The normalized output of a document loader."""

    title: str
    file_type: str
    segments: list[LoadedSegment] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Loader(Protocol):
    extensions: tuple[str, ...]

    def load(self, data: bytes, filename: str) -> LoadedDocument: ...
