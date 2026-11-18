"""HTML 解析器结构测试：role=heading、冒号标题、嵌套表格、SEC .htm 启发式。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.adapters.parsers.html import HtmlLoader


def _load(tmp_path: Path, html: str, name: str = "sample.html"):
    path = tmp_path / name
    path.write_text(html, encoding="utf-8")
    return HtmlLoader().load(str(path))


def _paths(doc) -> list[list[str]]:
    return [block.get("section_path", []) for block in doc.meta["blocks"]]


def _texts(doc) -> str:
    return "\n".join(block["text"] for block in doc.meta["blocks"])


def test_role_heading_with_aria_level(tmp_path) -> None:
    doc = _load(
        tmp_path,
        "<html><head><title>测试公告</title></head><body>"
        '<div role="heading" aria-level="1">年度报告</div>'
        "<p>总体情况。</p>"
        '<div role="heading" aria-level="2">经营情况</div>'
        "<p>营业收入增长。</p>"
        '<span role="heading" aria-level="3">风险提示</span>'
        "<p>风险可控。</p>"
        "</body></html>",
    )
    blocks = doc.meta["blocks"]
    assert any(
        block["text"].startswith("年度报告") and block["section_path"] == ["年度报告"]
        for block in blocks
    )
    assert any(
        "营业收入增长" in block["text"]
        and block["section_path"] == ["年度报告", "经营情况"]
        for block in blocks
    )
    assert any(
        "风险可控" in block["text"]
        and block["section_path"] == ["年度报告", "经营情况", "风险提示"]
        for block in blocks
    )


def test_heading_class_and_id(tmp_path) -> None:
    doc = _load(
        tmp_path,
        "<html><body>"
        '<div class="section-title">风险提示</div>'
        "<p>风险可控。</p>"
        '<div class="share-title">分享</div>'
        '<p id="article-heading">附件清单</p>'
        "<p>附件正文。</p>"
        "</body></html>",
    )
    paths = _paths(doc)
    assert any(path[-1:] == ["风险提示"] for path in paths)
    assert any(path[-1:] == ["附件清单"] for path in paths)
    assert all("分享" not in path for path in paths)


def test_colon_heading_is_not_metadata(tmp_path) -> None:
    doc = _load(
        tmp_path,
        "<html><body>"
        "<h2>办理流程：</h2><p>第一步提交材料。</p>"
        "<h2>索 引 号：</h2><p>000014349/2026-00001</p>"
        "<h3>重要事项：</h3><p>无。</p>"
        "</body></html>",
    )
    paths = _paths(doc)
    assert any(path[-1:] == ["办理流程："] for path in paths)
    assert any(path[-1:] == ["重要事项："] for path in paths)
    assert all("索引号" not in "".join(path) for path in paths)
    assert "000014349/2026-00001" in _texts(doc)


def test_nested_table_keeps_outer_rows(tmp_path) -> None:
    doc = _load(
        tmp_path,
        "<html><body><table>"
        "<tr><th>项目</th><th>金额</th></tr>"
        "<tr><td>收入</td><td>100"
        "<table><tr><td>子项</td><td>10</td></tr>"
        "<tr><td>子项2</td><td>20</td></tr></table>"
        "</td></tr>"
        "<tr><td>成本</td><td>60</td></tr>"
        "</table></body></html>",
    )
    tables = [block for block in doc.meta["blocks"] if block["is_table"]]
    assert tables
    body = "\n".join(block["text"] for block in tables)
    # 内层表并入外层单元格后，ASCII 管道符在外层表格中转为全角。
    assert "收入 | 100 子项 ｜ 10 子项2 ｜ 20" in body
    assert "成本 | 60" in body


def test_synthetic_sec_htm_style_headings(tmp_path) -> None:
    """无 h1-h6 的 SEC inline-XBRL 风格 .htm：短粗体/下划线行进入路径。"""
    doc = _load(
        tmp_path,
        "<html><head><title>example-20260930</title></head><body>"
        '<div style="display:none"><ix:header>SECRET-XBRL-DATA</ix:header></div>'
        '<div style="font-size:10pt;text-align:center">UNITED STATES</div>'
        '<div style="font-size:10pt;text-align:center">FORM 10-Q</div>'
        '<div style="font-size:10pt;font-weight:700">'
        "PART I — FINANCIAL INFORMATION</div>"
        '<div style="font-size:10pt;text-decoration:underline">'
        "Item 1. Financial Statements</div>"
        '<div style="font-size:8pt">'
        "This is a normal body paragraph that is long enough to be treated "
        "as plain content rather than a heading.</div>"
        '<div style="font-size:8pt;font-weight:700">Short bold line</div>'
        "<table><tr>"
        '<th><div><span style="font-size:8pt;font-weight:700">'
        "December 31,</span></div></th>"
        '<th><div><span style="font-size:8pt;font-weight:700">'
        "2026</span></div></th></tr>"
        "<tr><td><div>Assets</div></td><td><div>1,000</div></td></tr>"
        "</table>"
        '<div style="font-size:11pt;font-weight:700">'
        "Note 1 — Basis of Presentation</div>"
        '<div style="font-size:8pt">Basis text.</div>'
        "</body></html>",
        name="example-20260930.htm",
    )
    assert doc.format == "htm"
    body = _texts(doc)
    assert "SECRET-XBRL-DATA" not in body
    paths = _paths(doc)
    flat = ["".join(path) for path in paths]
    assert any("PART I — FINANCIAL INFORMATION" in path for path in flat)
    assert any("Item 1. Financial Statements" in path for path in flat)
    assert any("Note 1 — Basis of Presentation" in path for path in flat)
    assert all("Short bold line" not in path for path in flat)
    assert all("December 31," not in path for path in flat)
