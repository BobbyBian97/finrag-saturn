"""Excel 解析（F-01，内部数据库表导出）。一期仅 xlsx（openpyxl）。

.xls 需额外引入 xlrd（依赖准入评审后支持），当前按不支持格式显式处理。
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from finrag_saturn.adapters.parsers.common import build_document, make_block, table_text
from finrag_saturn.core.exceptions import UnsupportedFormatError
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class ExcelLoader(Loader):
    formats = frozenset({"xlsx"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        if p.suffix.lower() == ".xls":
            raise UnsupportedFormatError(
                "旧版 .xls 一期不支持，请另存为 .xlsx 后重试（FRS-RA-003 4.1）"
            )
        workbook = load_workbook(str(p), read_only=True, data_only=True)
        blocks: list[dict] = []
        texts: list[str] = []
        sheet_count = len(workbook.sheetnames)
        try:
            for sheet in workbook.worksheets:
                body = table_text(sheet.iter_rows(values_only=True))
                if body:
                    blocks.append(
                        make_block(
                            body,
                            section=sheet.title,
                            section_path=[sheet.title],
                            sheet=sheet.title,
                            is_table=True,
                        )
                    )
                    texts.append(f"【{sheet.title}】\n{body}")
        finally:
            workbook.close()

        doc = build_document(p, "xlsx", meta=meta)
        doc.meta["text"] = "\n\n".join(texts)
        doc.meta["blocks"] = blocks
        doc.meta["sheet_count"] = sheet_count
        return doc
