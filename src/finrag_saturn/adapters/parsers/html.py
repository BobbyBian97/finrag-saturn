"""HTML 解析（F-01，公告/舆情）：stdlib 提取正文与表格，剔除 script/style。"""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

from finrag_saturn.adapters.parsers.common import build_document, make_block, read_text_file
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class _HtmlTextExtractor(HTMLParser):
    """顺序提取正文段落与表格：表格转 " | " 行文本，作为整体块留存。"""

    _SKIP_TAGS = {"script", "style", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.title: str = ""
        self._skip_depth = 0
        self._in_title = False
        self._text_buf: list[str] = []
        self._table_rows: list[str] | None = None
        self._row_cells: list[str] = []
        self._cell_buf: list[str] | None = None

    def flush_text(self) -> None:
        text = "\n".join(
            line.strip() for line in "".join(self._text_buf).splitlines() if line.strip()
        )
        if text:
            self.blocks.append(make_block(text))
        self._text_buf = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "table":
            self.flush_text()
            self._table_rows = []
        elif tag == "tr" and self._table_rows is not None:
            self._row_cells = []
        elif tag in {"td", "th"} and self._table_rows is not None:
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in {"td", "th"} and self._cell_buf is not None:
            self._row_cells.append("".join(self._cell_buf).strip())
            self._cell_buf = None
        elif tag == "tr" and self._table_rows is not None:
            if any(self._row_cells):
                self._table_rows.append(" | ".join(self._row_cells))
            self._row_cells = []
        elif tag == "table" and self._table_rows is not None:
            body = "\n".join(self._table_rows)
            if body:
                self.blocks.append(make_block(body, is_table=True))
            self._table_rows = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self.title += data
        elif self._cell_buf is not None:
            self._cell_buf.append(data)
        elif self._table_rows is None:
            self._text_buf.append(data)


class HtmlLoader(Loader):
    formats = frozenset({"html", "htm"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        parser = _HtmlTextExtractor()
        parser.feed(read_text_file(p))
        parser.close()
        parser.flush_text()

        doc = build_document(
            p, p.suffix.lstrip(".").lower(), title=parser.title.strip() or None, meta=meta
        )
        doc.meta["blocks"] = parser.blocks
        doc.meta["text"] = "\n\n".join(b["text"] for b in parser.blocks)
        return doc
