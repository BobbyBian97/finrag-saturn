"""DOCX 解析（F-01）：正文顺序 + 标题栈 + TOC 排除 + 表格原位留存。

- 按 ``document.element.body`` 顺序遍历段落与表格，表格不再统一追加到末尾。
- ``toc*`` 样式、``目 录`` 及其后目录行跳过，直到首个正文标题（样式标题或
  文本标题均可，N5）；跳过数量写入日志便于审计。
- 标题文本作为后续正文块的首行保留；标题栈写入 ``section_path``。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from finrag_saturn.adapters.parsers.common import build_document, make_block, table_text
from finrag_saturn.core.ingest.headings import (
    detect_heading,
    is_toc_entry,
    is_toc_paragraph,
    normalize_heading,
)
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document

logger = logging.getLogger(__name__)

_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*(\d+)?$", re.IGNORECASE)
_BOLD_MAX_CHARS = 60


def _style_name(paragraph) -> str:  # noqa: ANN001 - python-docx Paragraph
    style = paragraph.style
    return (style.name if style is not None else "") or ""


def _style_heading_level(paragraph) -> int | None:  # noqa: ANN001
    match = _HEADING_STYLE_RE.match(_style_name(paragraph).strip())
    if not match:
        return None
    return int(match.group(1)) if match.group(1) else 1


def _is_bold_heading(paragraph) -> bool:  # noqa: ANN001
    """样式缺失时的兜底：整段短文本全部 run 加粗；仅在 TOC 区域外使用。"""
    text = paragraph.text.strip()
    if not text or len(text) > _BOLD_MAX_CHARS:
        return False
    runs = [run for run in paragraph.runs if run.text.strip()]
    return bool(runs) and all(bool(run.bold) for run in runs)


class DocxLoader(Loader):
    formats = frozenset({"docx"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        document = docx.Document(str(p))

        blocks: list[dict] = []
        heading_stack: list[tuple[int, str]] = []
        buffer: list[str] = []
        clause: str | None = None
        in_toc = False
        skipped_toc = 0

        def current_path() -> list[str]:
            return [title for _, title in heading_stack]

        def current_section() -> str | None:
            return heading_stack[-1][1] if heading_stack else None

        def flush() -> None:
            text = "\n".join(line for line in buffer if line.strip())
            buffer.clear()
            if text.strip():
                blocks.append(
                    make_block(
                        text,
                        section=current_section(),
                        section_path=current_path(),
                        clause=clause,
                    )
                )

        for child in document.element.body.iterchildren():
            tag = child.tag
            if tag.endswith("}p"):
                paragraph = Paragraph(child, document)
                text = paragraph.text.strip()
                if not text:
                    continue
                style_name = _style_name(paragraph)
                style_level = _style_heading_level(paragraph)
                detected = detect_heading(text)
                is_toc_style = style_name.lower().startswith("toc")
                toc_like = is_toc_paragraph(style_name, text)

                if in_toc:
                    # N5：样式标题与文本标题都可退出目录区域；无页码的
                    # 短正文也不再被目录区域吞掉。
                    if style_level is not None or detected is not None:
                        in_toc = False
                    elif toc_like or is_toc_entry(text):
                        skipped_toc += 1
                        continue
                    else:
                        in_toc = False
                elif is_toc_style or toc_like:
                    in_toc = True
                    skipped_toc += 1
                    continue

                if detected is not None and detected.is_clause:
                    # m-1：条款行前先落盘。否则引导段落（标题/前言）会与后续
                    # 条款同块，flush 时块级 clause 被最后一个条款覆盖，chunker
                    # 再把它当作整块 seed_clause，使前言 chunk 误标条款。
                    # 每个块至多含一条条款行，块级 clause 即该块起始条款。
                    flush()
                    clause = detected.text
                    buffer.append(text)
                    continue

                level: int | None = style_level
                if level is None and detected is not None:
                    level = detected.level
                if level is None and _is_bold_heading(paragraph):
                    level = 1

                if level is not None:
                    flush()
                    title = (
                        detected.text
                        if detected is not None and not detected.is_clause
                        else normalize_heading(text)
                    )
                    heading_stack[:] = [
                        entry for entry in heading_stack if entry[0] < level
                    ]
                    heading_stack.append((level, title))
                    clause = None
                    # 标题文本作为正文块首行保留。
                    buffer.append(text)
                    continue

                buffer.append(text)
            elif tag.endswith("}tbl"):
                flush()
                table = Table(child, document)
                body = table_text(
                    [[cell.text for cell in row.cells] for row in table.rows]
                )
                if body:
                    blocks.append(
                        make_block(
                            body,
                            section=current_section(),
                            section_path=current_path(),
                            clause=clause,
                            is_table=True,
                        )
                    )
        flush()

        if skipped_toc:
            logger.info(
                "docx_toc_skipped file=%s lines=%d", p.name, skipped_toc
            )

        doc = build_document(p, "docx", meta=meta)
        doc.meta["blocks"] = blocks
        doc.meta["text"] = "\n\n".join(b["text"] for b in blocks)
        if skipped_toc:
            doc.meta["skipped_toc_lines"] = skipped_toc
        return doc
