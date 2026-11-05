"""CSV and XLSX loaders that turn rows into citable text segments."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..errors import IngestionError
from .base import LoadedDocument, LoadedSegment
from .text import decode_bytes


def _normalize_header(cells: Sequence[Any]) -> list[str]:
    header: list[str] = []
    seen: dict[str, int] = {}
    for index, cell in enumerate(cells):
        name = str(cell).strip() if cell is not None else ""
        name = name or f"column_{index + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        header.append(name)
    return header


def _format_row(header: Sequence[str], cells: Sequence[Any]) -> str:
    parts: list[str] = []
    for index, cell in enumerate(cells):
        value = "" if cell is None else str(cell).strip()
        if not value:
            continue
        name = header[index] if index < len(header) else f"column_{index + 1}"
        parts.append(f"{name}: {value}")
    return " | ".join(parts)


def _row_segment(
    text: str, *, sheet: str | None, row_number: int, file_format: str
) -> LoadedSegment:
    return LoadedSegment(
        text=text,
        sheet=sheet,
        row_start=row_number,
        row_end=row_number,
        metadata={"format": file_format, "kind": "table_row"},
    )


class TabularLoader:
    extensions = (".csv", ".xlsx", ".xlsm")

    def load(self, data: bytes, filename: str) -> LoadedDocument:
        suffix = Path(filename).suffix.lower()
        if suffix == ".csv":
            return self._load_csv(data, filename)
        return self._load_xlsx(data, filename)

    def _load_csv(self, data: bytes, filename: str) -> LoadedDocument:
        text = decode_bytes(data)
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel

        rows = list(csv.reader(io.StringIO(text), dialect))
        segments: list[LoadedSegment] = []
        header: list[str] | None = None
        header_row = 0

        for row_number, cells in enumerate(rows, start=1):
            if not any(str(cell).strip() for cell in cells):
                continue
            if header is None:
                header = _normalize_header(cells)
                header_row = row_number
                continue
            formatted = _format_row(header, cells)
            if formatted:
                segments.append(
                    _row_segment(
                        formatted, sheet=None, row_number=row_number, file_format="csv"
                    )
                )

        if header is None or not segments:
            raise IngestionError("CSV 中没有可用的数据行（需要表头 + 至少一行数据）")

        return LoadedDocument(
            title=Path(filename).stem,
            file_type="csv",
            segments=segments,
            metadata={
                "format": "csv",
                "delimiter": dialect.delimiter,
                "header_row": header_row,
            },
        )

    def _load_xlsx(self, data: bytes, filename: str) -> LoadedDocument:
        try:
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:
            raise IngestionError(f"无法读取 Excel 文件：{exc}") from exc

        segments: list[LoadedSegment] = []
        sheet_names: list[str] = []
        try:
            for sheet in workbook.worksheets:
                sheet_names.append(sheet.title)
                header: list[str] | None = None
                data_rows = 0
                rows: Iterable[Sequence[Any]] = sheet.iter_rows(values_only=True)
                for row_number, cells in enumerate(rows, start=1):
                    if not any(str(cell).strip() for cell in cells if cell is not None):
                        continue
                    if header is None:
                        header = _normalize_header(cells)
                        continue
                    formatted = _format_row(header, cells)
                    if formatted:
                        segments.append(
                            _row_segment(
                                formatted,
                                sheet=sheet.title,
                                row_number=row_number,
                                file_format="xlsx",
                            )
                        )
                        data_rows += 1
                if header is None or data_rows == 0:
                    continue
        finally:
            workbook.close()

        if not segments:
            raise IngestionError("Excel 文件中没有可用的数据行（需要表头 + 至少一行数据）")

        return LoadedDocument(
            title=Path(filename).stem,
            file_type="xlsx",
            segments=segments,
            metadata={"format": "xlsx", "sheets": sheet_names},
        )
