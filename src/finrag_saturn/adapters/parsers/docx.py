"""DOCX 解析（F-01）：段落按标题分节，表格整体留存（F-02）。"""
from __future__ import annotations

from pathlib import Path

import docx

from finrag_saturn.adapters.parsers.common import build_document, make_block, table_text
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


def _is_heading(paragraph) -> bool:  # noqa: ANN001 - python-docx Paragraph
    style = (paragraph.style.name if paragraph.style is not None else "") or ""
    return style.startswith("Heading") or style.startswith("标题")


class DocxLoader(Loader):
    formats = frozenset({"docx"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        document = docx.Document(str(p))

        blocks: list[dict] = []
        section: str | None = None
        buffer: list[str] = []

        def flush() -> None:
            nonlocal buffer
            text = "\n".join(line for line in buffer if line.strip())
            if text.strip():
                blocks.append(make_block(text, section=section))
            buffer = []

        for para in document.paragraphs:
            text = para.text.strip()
            if not text:
                continue
            if _is_heading(para):
                flush()
                section = text
            else:
                buffer.append(text)
        flush()

        for table in document.tables:
            body = table_text([[cell.text for cell in row.cells] for row in table.rows])
            if body:
                blocks.append(make_block(body, section=section, is_table=True))

        doc = build_document(p, "docx", meta=meta)
        doc.meta["blocks"] = blocks
        doc.meta["text"] = "\n\n".join(b["text"] for b in blocks)
        return doc
