"""Plain text and Markdown loaders."""

from __future__ import annotations

import re
from pathlib import Path

from .base import LoadedDocument, LoadedSegment

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def decode_bytes(data: bytes) -> str:
    """Decode UTF-8 (with BOM) and fall back to GB18030 for Chinese files."""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _document_title(text: str, filename: str) -> tuple[str, str | None]:
    """Return the title and (if present) the first H1 heading."""
    for line in text.splitlines():
        match = _HEADING_RE.match(line)
        if match and len(match.group(1)) == 1:
            heading = match.group(2).strip()
            return heading or Path(filename).stem, heading or None
    return Path(filename).stem, None


class TextLoader:
    extensions = (".txt", ".md", ".markdown")

    def load(self, data: bytes, filename: str) -> LoadedDocument:
        text = decode_bytes(data)
        suffix = Path(filename).suffix.lower()
        file_type = "markdown" if suffix in {".md", ".markdown"} else "text"

        if file_type == "text":
            return LoadedDocument(
                title=Path(filename).stem,
                file_type=file_type,
                segments=[LoadedSegment(text=text, metadata={"format": "text"})]
                if text.strip()
                else [],
                metadata={"format": "text"},
            )

        title, _ = _document_title(text, filename)
        heading_stack: list[tuple[int, str]] = []
        buffer: list[str] = []
        segments: list[LoadedSegment] = []

        def current_heading() -> str | None:
            if not heading_stack:
                return None
            return " > ".join(heading for _, heading in heading_stack)

        def flush() -> None:
            content = "\n\n".join(part for part in buffer if part.strip()).strip()
            if content:
                segments.append(
                    LoadedSegment(
                        text=content,
                        heading=current_heading(),
                        metadata={"format": "markdown"},
                    )
                )
            buffer.clear()

        for line in text.splitlines():
            match = _HEADING_RE.match(line)
            if match:
                flush()
                level = len(match.group(1))
                heading = match.group(2).strip()
                heading_stack = [item for item in heading_stack if item[0] < level]
                heading_stack.append((level, heading))
            else:
                buffer.append(line)
        flush()

        return LoadedDocument(
            title=title,
            file_type=file_type,
            segments=segments,
            metadata={"format": "markdown"},
        )
