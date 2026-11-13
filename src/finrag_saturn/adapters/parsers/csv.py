"""CSV 解析（F-01）：整表结构化为表格块，数值不丢失（F-02）。"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from finrag_saturn.adapters.parsers.common import (
    build_document,
    make_block,
    read_text_file,
    table_text,
)
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class CsvLoader(Loader):
    formats = frozenset({"csv"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        text = read_text_file(p).lstrip("\ufeff")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text), dialect))
        body = table_text(rows)

        doc = build_document(p, "csv", meta=meta)
        doc.meta["text"] = body
        doc.meta["blocks"] = [make_block(body, is_table=True)] if body else []
        doc.meta["row_count"] = len(rows)
        return doc
