"""Loader 公共工具：字节解码回退与 Document 构造（F-01）。"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from pathlib import Path

from finrag_saturn.types import Document

_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")


def decode_bytes(data: bytes) -> str:
    """按常见中文编码依次尝试解码（金融文本常见 GBK/GB18030）。"""
    for enc in _ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_text_file(path: Path) -> str:
    return decode_bytes(path.read_bytes())


def make_block(
    text: str,
    *,
    page: int | None = None,
    section: str | None = None,
    is_table: bool = False,
) -> dict:
    """构造 Chunker 消费的内容块；表格块整体切片（F-02）。"""
    return {"text": text, "page": page, "section": section, "is_table": is_table}


def table_text(rows: Sequence[Sequence[object]]) -> str:
    """二维表格转文本：单元格以 " | " 连接，行以换行分隔（数值不丢失）。"""
    lines: list[str] = []
    for row in rows:
        cells = ["" if cell is None else str(cell).strip() for cell in row]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def build_document(
    source: str | Path,
    fmt: str,
    *,
    title: str | None = None,
    meta: dict | None = None,
) -> Document:
    """Loaders 统一构造 Document；corpus_id / 分级由 IngestService 覆盖。"""
    p = Path(source)
    merged_meta: dict = {"filename": p.name, "text": "", "blocks": []}
    if meta:
        merged_meta.update(meta)
    return Document(
        id=uuid.uuid4().hex,
        corpus_id="",
        title=title or p.stem,
        source_uri=str(source),
        format=fmt,
        meta=merged_meta,
    )
