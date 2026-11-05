"""DOCX loader preserving heading paths and table text."""

from __future__ import annotations

import io
import re
from pathlib import Path

from docx import Document as open_docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from ..errors import IngestionError
from .base import LoadedDocument, LoadedSegment

_HEADING_STYLE_RE = re.compile(r"(?:heading|标题)\s*(\d+)", re.IGNORECASE)


def _heading_level(style_name: str | None) -> int | None:
    if not style_name:
        return None
    match = _HEADING_STYLE_RE.search(style_name)
    return int(match.group(1)) if match else None


def _format_table(table: Table) -> list[str]:
    lines: list[str] = []
    for row in table.rows:
        cells = [re.sub(r"\s+", " ", cell.text).strip() for cell in row.cells]
        if any(cells):
            lines.append(" | ".join(cells))
    return lines


class DocxLoader:
    extensions = (".docx",)

    def load(self, data: bytes, filename: str) -> LoadedDocument:
        try:
            document = open_docx(io.BytesIO(data))
        except Exception as exc:
            raise IngestionError(f"无法读取 DOCX：{exc}") from exc

        heading_stack: list[tuple[int, str]] = []
        sections: list[LoadedSegment] = []
        buffer: list[str] = []

        def current_heading() -> str | None:
            if not heading_stack:
                return None
            return " > ".join(heading for _, heading in heading_stack)

        def flush() -> None:
            content = "\n\n".join(part for part in buffer if part.strip()).strip()
            if content:
                sections.append(
                    LoadedSegment(
                        text=content,
                        heading=current_heading(),
                        metadata={"format": "docx"},
                    )
                )
            buffer.clear()

        try:
            blocks = document.iter_inner_content()
            for block in blocks:
                if isinstance(block, Paragraph):
                    text = block.text.strip()
                    if not text:
                        continue
                    level = _heading_level(block.style.name if block.style else None)
                    if level is not None:
                        flush()
                        heading_stack = [item for item in heading_stack if item[0] < level]
                        heading_stack.append((level, text))
                    else:
                        buffer.append(text)
                elif isinstance(block, Table):
                    buffer.extend(_format_table(block))
        except Exception as exc:
            raise IngestionError(f"DOCX 解析失败：{exc}") from exc
        flush()

        title = ""
        try:
            title = str(document.core_properties.title or "").strip()
        except Exception:
            title = ""

        return LoadedDocument(
            title=title or Path(filename).stem,
            file_type="docx",
            segments=sections,
            metadata={"format": "docx"},
        )
