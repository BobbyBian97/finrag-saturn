from __future__ import annotations

import io

import pytest
from docx import Document as DocxDocument
from openpyxl import Workbook
from pypdf import PdfWriter

from finrag_saturn.errors import IngestionError, UnsupportedFormatError
from finrag_saturn.loaders import load_bytes


def _make_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        (
            b"<< /Length "
            + str(len(content)).encode("ascii")
            + b" >>\nstream\n"
            + content
            + b"\nendstream"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"

    xref_offset = len(output)
    output += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    output += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        output += f"{offset:010d} 00000 n \n".encode("ascii")
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    return bytes(output)


def test_txt_utf8() -> None:
    document = load_bytes("营业收入为100亿元。".encode(), "report.txt")
    assert document.title == "report"
    assert document.segments[0].text == "营业收入为100亿元。"


def test_txt_gb18030_fallback() -> None:
    document = load_bytes("营业收入为100亿元。".encode("gb18030"), "legacy.txt")
    assert "营业收入" in document.segments[0].text


def test_markdown_headings() -> None:
    markdown = "# 年报\n\n公司概述。\n\n## 财务数据\n\n营业收入100亿元。\n"
    document = load_bytes(markdown.encode(), "年报名.md")
    assert document.title == "年报"
    assert document.segments[0].heading == "年报"
    assert document.segments[1].heading == "年报 > 财务数据"
    assert "营业收入100亿元" in document.segments[1].text


def test_pdf_page_metadata() -> None:
    pdf = _make_pdf("FinRAG revenue 100 million")
    document = load_bytes(pdf, "annual_report.pdf")
    assert document.file_type == "pdf"
    assert document.segments[0].page == 1
    assert "revenue" in document.segments[0].text.lower()


def test_blank_pdf_rejected() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(IngestionError, match="扫描件"):
        load_bytes(buffer.getvalue(), "scanned.pdf")


def test_docx_heading_and_table() -> None:
    document = DocxDocument()
    document.core_properties.title = "测试年报"
    document.add_heading("经营情况", level=1)
    document.add_paragraph("2024年营业收入为100亿元。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "科目"
    table.cell(0, 1).text = "2024"
    table.cell(1, 0).text = "营业收入"
    table.cell(1, 1).text = "100"
    buffer = io.BytesIO()
    document.save(buffer)

    loaded = load_bytes(buffer.getvalue(), "report.docx")
    assert loaded.title == "测试年报"
    assert loaded.segments[0].heading == "经营情况"
    assert "营业收入 | 100" in loaded.segments[0].text


def test_xlsx_row_metadata() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "财务"
    sheet.append(["科目", "2024"])
    sheet.append(["营业收入", 100])
    sheet.append(["净利润", 20])
    buffer = io.BytesIO()
    workbook.save(buffer)

    loaded = load_bytes(buffer.getvalue(), "financials.xlsx")
    assert len(loaded.segments) == 2
    first = loaded.segments[0]
    assert first.sheet == "财务"
    assert first.row_start == 2
    assert "科目: 营业收入" in first.text
    assert "2024: 100" in first.text


def test_csv_rows_and_encoding() -> None:
    data = "科目,2024\n营业收入,100\n净利润,20\n".encode("gb18030")
    loaded = load_bytes(data, "financials.csv")
    assert len(loaded.segments) == 2
    assert loaded.segments[0].row_start == 2
    assert loaded.segments[1].row_start == 3
    assert "科目: 净利润" in loaded.segments[1].text
    assert "2024: 20" in loaded.segments[1].text


def test_unsupported_extension() -> None:
    with pytest.raises(UnsupportedFormatError):
        load_bytes(b"hello", "notes.xyz")


def test_empty_file() -> None:
    with pytest.raises(IngestionError):
        load_bytes(b"", "empty.txt")
