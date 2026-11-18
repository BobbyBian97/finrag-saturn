"""Loader 公共工具：字节解码回退与 Document 构造（F-01）。"""
from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from pathlib import Path

from finrag_saturn.types import Document

_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")
_CELL_BREAK_RE = re.compile(r"\s*[\r\n]+\s*")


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
    section_path: Sequence[str] | None = None,
    clause: str | None = None,
    sheet: str | None = None,
) -> dict:
    """构造 Chunker 消费的内容块；结构字段仅非空时写入（P0-2）。"""
    block: dict = {
        "text": text,
        "page": page,
        "section": section,
        "is_table": is_table,
    }
    path = [str(item) for item in (section_path or []) if item]
    if path:
        block["section_path"] = path
    if clause:
        block["clause"] = clause
    if sheet:
        block["sheet"] = sheet
    return block


def table_text(rows: Sequence[Sequence[object]]) -> str:
    """二维表格转文本：单元格以 " | " 连接，行以换行分隔（数值不丢失）。

    单元格内换行归一化为空格，ASCII ``|`` 转全角 ``｜``，避免 ``row.split(" | ")``
    错列（P2-5）。
    """
    lines: list[str] = []
    for row in rows:
        cells: list[str] = []
        for cell in row:
            value = "" if cell is None else str(cell)
            value = _CELL_BREAK_RE.sub(" ", value).strip()
            value = value.replace("|", "｜")
            cells.append(value)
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
