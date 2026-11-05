"""Document loader registry."""

from __future__ import annotations

from pathlib import Path

from ..errors import IngestionError, UnsupportedFormatError
from .base import LoadedDocument, LoadedSegment, Loader
from .docx import DocxLoader
from .pdf import PdfLoader
from .tabular import TabularLoader
from .text import TextLoader

_LOADERS: tuple[Loader, ...] = (
    TextLoader(),
    PdfLoader(),
    DocxLoader(),
    TabularLoader(),
)

_REGISTRY: dict[str, Loader] = {
    extension: loader for loader in _LOADERS for extension in loader.extensions
}

DEFAULT_EXTENSIONS: tuple[str, ...] = tuple(sorted(_REGISTRY))


def supported_extensions() -> tuple[str, ...]:
    """Return file extensions accepted by ``add_file`` and the UI."""
    return DEFAULT_EXTENSIONS


def load_bytes(data: bytes, filename: str) -> LoadedDocument:
    """Parse raw bytes using the loader registered for the file extension."""
    if not data:
        raise IngestionError("文件为空")
    extension = Path(filename).suffix.lower()
    loader = _REGISTRY.get(extension)
    if loader is None:
        supported = ", ".join(DEFAULT_EXTENSIONS)
        raise UnsupportedFormatError(
            f"不支持的文件格式 {extension or '(无扩展名)'}；支持：{supported}"
        )
    return loader.load(data, filename)


__all__ = [
    "DEFAULT_EXTENSIONS",
    "LoadedDocument",
    "LoadedSegment",
    "Loader",
    "load_bytes",
    "supported_extensions",
]
