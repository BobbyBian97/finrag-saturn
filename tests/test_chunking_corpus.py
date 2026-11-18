"""真实语料门（opt-in）：FINRAG_CORPUS_DIR=... pytest tests/test_chunking_corpus.py。

缺目录或目录内无支持文件时 skip；skip 不计为通过（§8.1）。
HTML/HTM 按文件报告「路径非空率」与「路径正确率」，门限按 plan §9：
21 个 HTML 系文件合并路径非空率 ≥ 80%（不采用「有路径即 GOOD」布尔口径）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from finrag_saturn.adapters.parsers.docx import DocxLoader
from finrag_saturn.adapters.parsers.html import HtmlLoader
from finrag_saturn.adapters.parsers.pdf import PdfLoader
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.types import ChunkPolicy

_CORPUS_DIR = os.environ.get("FINRAG_CORPUS_DIR", "").strip()
_HTML_THRESHOLD = 0.80


def _iter_files(suffix: str, *, limit: int | None) -> list[Path]:
    root = Path(_CORPUS_DIR) if _CORPUS_DIR else None
    if root is None or not root.is_dir():
        pytest.skip("未设置 FINRAG_CORPUS_DIR，语料门 skip（不计通过）")
    candidates = sorted(root.rglob(f"*{suffix}"))
    return candidates[:limit] if limit is not None else candidates


def _assert_chunks(doc):
    chunks = FixedWindowChunker(ChunkPolicy()).chunk(doc)
    assert chunks
    for chunk in chunks:
        payload = json.dumps(
            chunk.anchor, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        assert len(payload) <= 2048
        assert chunk.anchor["strategy_version"] == 2
        assert len(chunk.anchor.get("warnings", [])) <= 3
        for title in chunk.anchor.get("section_path", []):
            compact = title.replace(" ", "").lower()
            assert not compact.startswith("toc")
            # 只拒绝独立目录标题；年报合法章节如“重要提示、目录和释义”不视为 TOC。
            assert compact not in {"目录", "目次", "toc"}
    return chunks


def _path_is_correct(path: list[str]) -> bool:
    """路径正确（plan §9）：非空、无 TOC 标题、无相邻重复、单段 ≤40 字符。"""
    if not path:
        return False
    compact = [title.strip() for title in path]
    if any(not title or len(title) > 40 for title in compact):
        return False
    if any(left == right for left, right in zip(compact, compact[1:])):
        return False
    for title in compact:
        merged = title.replace(" ", "").lower()
        if merged.startswith("toc") or merged in {"目录", "目次", "toc"}:
            return False
    return True


def test_real_docx_chunking_contract() -> None:
    files = _iter_files(".docx", limit=5)
    if not files:
        pytest.skip("语料目录内无 DOCX，skip（不计通过）")
    loader = DocxLoader()
    for path in files:
        doc = loader.load(path)
        _assert_chunks(doc)
        assert doc.meta["blocks"]


def test_real_pdf_chunking_contract() -> None:
    files = _iter_files(".pdf", limit=2)
    if not files:
        pytest.skip("语料目录内无 PDF，skip（不计通过）")
    loader = PdfLoader()
    for path in files:
        doc = loader.load(path)
        assert doc.meta["blocks"], f"{path.name} 无文本层"
        _assert_chunks(doc)


def test_real_html_chunking_structure() -> None:
    """清单内 .html + .htm 全量结构门：按文件输出覆盖率，合并门限 ≥80%。"""
    files = _iter_files(".html", limit=None) + _iter_files(".htm", limit=None)
    if not files:
        pytest.skip("语料目录内无 HTML/HTM，skip（不计通过）")
    loader = HtmlLoader()
    records: list[dict] = []
    for path in files:
        doc = loader.load(path)
        assert doc.meta["blocks"], f"{path.name} 无正文块"
        chunks = _assert_chunks(doc)
        with_path = sum(
            1 for chunk in chunks if chunk.anchor.get("section_path")
        )
        correct = sum(
            1
            for chunk in chunks
            if _path_is_correct(chunk.anchor.get("section_path") or [])
        )
        records.append(
            {
                "name": path.name,
                "ext": path.suffix.lower().lstrip("."),
                "chunks": len(chunks),
                "with_path": with_path,
                "correct": correct,
            }
        )

    lines: list[str] = []
    for record in records:
        total = record["chunks"]
        rate = record["with_path"] / total if total else 0.0
        correct_rate = (
            record["correct"] / record["with_path"]
            if record["with_path"]
            else 0.0
        )
        flag = "" if rate >= _HTML_THRESHOLD else "  [未达 80%]"
        lines.append(
            f"{record['ext']:4s} {record['name']}: "
            f"chunks={total} path={record['with_path']} "
            f"非空率={rate:.1%} 正确率={correct_rate:.1%}{flag}"
        )
    by_ext: dict[str, list[int]] = {}
    for record in records:
        bucket = by_ext.setdefault(record["ext"], [0, 0, 0])
        bucket[0] += record["chunks"]
        bucket[1] += record["with_path"]
        bucket[2] += record["correct"]
    total_chunks = sum(item[0] for item in by_ext.values())
    total_path = sum(item[1] for item in by_ext.values())
    total_correct = sum(item[2] for item in by_ext.values())
    for ext, (chunks, with_path, correct) in sorted(by_ext.items()):
        correct_rate = correct / with_path if with_path else 0.0
        lines.append(
            f"小计 {ext}: {with_path}/{chunks} = "
            f"{with_path / chunks:.1%}；正确率={correct_rate:.1%}（按有路径块）"
        )
    aggregate = total_path / total_chunks if total_chunks else 0.0
    correctness = total_correct / total_path if total_path else 0.0
    lines.append(
        f"合计 HTML+HTM: {total_path}/{total_chunks} = {aggregate:.1%}；"
        f"正确率={correctness:.1%}（门限 {_HTML_THRESHOLD:.0%}）"
    )
    report = "\n".join(lines)
    print(report, flush=True)
    assert aggregate >= _HTML_THRESHOLD, (
        f"HTML/HTM 路径非空率 {aggregate:.1%} < {_HTML_THRESHOLD:.0%}\n{report}"
    )
    assert correctness >= 0.95, f"HTML/HTM 路径正确率 {correctness:.1%} < 95%\n{report}"
