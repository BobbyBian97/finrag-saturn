"""纯文本解析（F-01）。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.adapters.parsers.common import build_document, make_block, read_text_file
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class TextLoader(Loader):
    formats = frozenset({"txt", "md"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        text = read_text_file(p)
        doc = build_document(p, p.suffix.lstrip(".").lower(), meta=meta)
        doc.meta["text"] = text
        doc.meta["blocks"] = [make_block(text)] if text.strip() else []
        doc.meta["char_count"] = len(text)
        return doc
