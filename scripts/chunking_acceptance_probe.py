"""切片 v2 只读验收探针（复核/验收报告可复算证据）。

用法：
    python scripts/chunking_acceptance_probe.py [--corpus DIR] [--pdf]

默认从 FINRAG_CORPUS_DIR 或同级 finrag-saturn-local/corpus 读取真实语料；
--pdf 额外跑三一重工年报（较慢，约 1 分钟）。脚本只读，不修改语料或数据库。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import _local_paths  # noqa: E402

from finrag_saturn.adapters.parsers.csv import CsvLoader  # noqa: E402
from finrag_saturn.adapters.parsers.docx import DocxLoader  # noqa: E402
from finrag_saturn.adapters.parsers.excel import ExcelLoader  # noqa: E402
from finrag_saturn.adapters.parsers.html import HtmlLoader  # noqa: E402
from finrag_saturn.adapters.parsers.text import TextLoader  # noqa: E402
from finrag_saturn.core.ingest.chunkers import (  # noqa: E402
    FixedWindowChunker,
    _finalize_anchor,
)
from finrag_saturn.core.ingest.quality import audit_chunks  # noqa: E402
from finrag_saturn.core.ingest.tables import plan_table  # noqa: E402
from finrag_saturn.core.ingest.windows import split_windows  # noqa: E402
from finrag_saturn.types import ChunkPolicy, Document  # noqa: E402

LOADERS = {
    ".html": HtmlLoader,
    ".htm": HtmlLoader,
    ".docx": DocxLoader,
    ".csv": CsvLoader,
    ".txt": TextLoader,
    ".xlsx": ExcelLoader,
}
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
TOC_PATH_BAD = re.compile(r"^(?:目\s*录|目次|toc)$", re.IGNORECASE)


def _json_size(value: dict) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


def _path_good(path: list[str]) -> bool:
    if not path:
        return False
    compact = [str(item).strip() for item in path]
    if any(not item or len(item) > 40 for item in compact):
        return False
    if any(left == right for left, right in zip(compact, compact[1:])):
        return False
    for item in compact:
        merged = item.replace(" ", "").lower()
        if merged.startswith("toc") or TOC_PATH_BAD.match(merged):
            return False
    return True


def _boundaries_inside(text: str, token: str, pieces) -> int:
    offsets: list[tuple[int, int]] = []
    start = 0
    while True:
        index = text.find(token, start)
        if index < 0:
            break
        offsets.append((index, index + len(token)))
        start = index + 1
    violations = 0
    for piece in pieces:
        for token_start, token_end in offsets:
            if token_start < piece.char_start < token_end:
                violations += 1
            if token_start < piece.char_end < token_end:
                violations += 1
    return violations


def core_checks() -> dict:
    date = "２０２４年１２月３１日"
    text = (date + "，营业收入为１２．５亿元。") * 12
    pieces = split_windows(text, size=100, overlap=20)
    long_token = "9" * 700 + ".5"
    long_text = (long_token + "，") * 4
    long_pieces = split_windows(long_text, size=800, overlap=120)
    benign = split_windows("12345 " * 3000, size=800, overlap=120)
    false_warnings = sum(
        1 for piece in benign if "protected_token_hard_cut" in piece.warning
    )

    header_text = (
        "科目 | 金额 | 占比\n"
        "项目 | 2024年 | 2023年\n"
        "营业收入 | 12.5 | 10.0\n"
        "营业成本 | 8.0 | 7.0"
    )
    plan = plan_table(header_text, max_chars=1275)
    multiline_header = bool(
        plan and "table_plan_uncertain" in plan.warnings
    )

    doc = Document(
        id="probe",
        corpus_id="probe",
        title="测试文档",
        source_uri="t.txt",
        format="txt",
        meta={
            "blocks": [
                {"text": "第一条 短句一。", "page": 1, "clause": "第一条"},
                {"text": "短句二。", "page": 1, "clause": "第一条"},
            ]
        },
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=50)
    ).chunk(doc)
    cross_block_prevented = len(chunks) == 2 and all(
        "fragment_spans" not in chunk.anchor for chunk in chunks
    )

    extreme = _finalize_anchor(
        {
            "title": "标" * 80,
            "source_uri": "源" * 300,
            "format": "x" * 5000,
            "strategy_version": 2,
            "block_index": 0,
            "block_kind": "table",
            "char_start": 0,
            "char_end": 10,
            "char_exact": True,
            "section_path": ["段" * 40] * 4,
            "clause": "条" * 40,
            "sheet": "表" * 40,
            "table_header": "头" * 220,
            "table_unit": "位" * 140,
            "warnings": ["protected_token_hard_cut", "cell_split", "x"],
        }
    )
    return {
        "fullwidth_date_boundary_violations": _boundaries_inside(text, date, pieces),
        "fullwidth_amount_boundary_violations": _boundaries_inside(
            text, "１２．５亿元", pieces
        ),
        "long_decimal_boundary_violations": _boundaries_inside(
            long_text, long_token, long_pieces
        ),
        "false_hard_cut_warnings": false_warnings,
        "multiline_header_uncertain": multiline_header,
        "cross_block_merge_prevented": cross_block_prevented,
        "extreme_anchor_bytes": _json_size(extreme),
        "extreme_anchor_ok": _json_size(extreme) <= 2048,
    }


def contract_checks(corpus: Path) -> tuple[dict, dict]:
    chunker = FixedWindowChunker(ChunkPolicy())
    sizes: list[int] = []
    by_ext: dict[str, list[int]] = {}
    counts: Counter = Counter()
    invalid_spans: Counter = Counter()
    invalid_envelopes: Counter = Counter()
    over_cap = warnings_over = bad_version = 0
    html_stats: Counter = Counter()
    html_files: list[dict] = []
    docx_chunks = docx_good = 0
    audit_chunks_total = numeric_failed = numeric_missing = 0
    tables_without_header = 0
    coverage_weighted = correct_weighted = 0.0
    audit_warnings: Counter = Counter()
    audit_failures: list[dict] = []

    files = [
        path
        for suffix in LOADERS
        for path in sorted(corpus.rglob(f"*{suffix}"))
    ]
    for path in files:
        doc = LOADERS[path.suffix.lower()]().load(path)
        blocks = doc.meta.get("blocks") or []
        ext = path.suffix.lower()
        path_ok = 0
        doc_chunks = chunker.chunk(doc)
        audit = audit_chunks(doc, doc_chunks, policy=chunker.policy)
        audit_chunks_total += audit.chunk_count
        numeric_failed += 0 if audit.numeric_multiset_ok else 1
        numeric_missing += audit.numeric_missing_count
        tables_without_header += audit.tables_without_header
        coverage_weighted += audit.section_coverage * audit.chunk_count
        correct_weighted += audit.section_correct * audit.chunk_count
        audit_warnings.update(audit.warnings)
        if not audit.numeric_multiset_ok:
            audit_failures.append(
                {
                    "name": path.name,
                    "missing": audit.numeric_missing_count,
                    "sample": audit.missing_numeric[:10],
                }
            )
        for chunk in doc_chunks:
            size = _json_size(chunk.anchor)
            sizes.append(size)
            by_ext.setdefault(ext, []).append(size)
            counts[ext] += 1
            if size > 2048:
                over_cap += 1
            if len(chunk.anchor.get("warnings", [])) > 3:
                warnings_over += 1
            if chunk.anchor.get("strategy_version") != 2:
                bad_version += 1
            if _path_good(chunk.anchor.get("section_path") or []):
                path_ok += 1
                if ext == ".docx":
                    docx_good += 1
            if ext == ".docx":
                docx_chunks += 1
            block_index = chunk.anchor.get("block_index")
            if not isinstance(block_index, int) or not (
                0 <= block_index < len(blocks)
            ):
                invalid_spans[ext] += 1
                continue
            block_len = len(str(blocks[block_index].get("text") or ""))
            start = chunk.anchor.get("char_start")
            end = chunk.anchor.get("char_end")
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or not (0 <= start < end <= block_len)
            ):
                invalid_envelopes[ext] += 1
            for span in chunk.anchor.get("fragment_spans", []):
                if (
                    not isinstance(span, list)
                    or len(span) != 2
                    or not all(isinstance(item, int) for item in span)
                    or not (0 <= span[0] < span[1] <= block_len)
                    or not (start <= span[0] < span[1] <= end)
                ):
                    invalid_spans[ext] += 1
        if ext in {".html", ".htm"}:
            with_path = sum(
                1 for chunk in doc_chunks if chunk.anchor.get("section_path")
            )
            good = sum(
                1
                for chunk in doc_chunks
                if _path_good(chunk.anchor.get("section_path") or [])
            )
            html_stats["chunks"] += len(doc_chunks)
            html_stats["with_path"] += with_path
            html_stats["correct"] += good
            rate = with_path / len(doc_chunks) if doc_chunks else 0.0
            html_files.append(
                {
                    "name": path.name,
                    "ext": ext.lstrip("."),
                    "chunks": len(doc_chunks),
                    "with_path": with_path,
                    "nonempty_rate": round(rate, 4),
                    "correct_rate": round(good / with_path, 4) if with_path else 0.0,
                }
            )

    sizes.sort()
    summary = {
        "files": len(files),
        "chunks": len(sizes),
        "anchor_p95_bytes": sizes[int(len(sizes) * 0.95)] if sizes else 0,
        "anchor_max_bytes": sizes[-1] if sizes else 0,
        "over_2048": over_cap,
        "warnings_over_3": warnings_over,
        "bad_strategy_version": bad_version,
        "invalid_fragment_spans": sum(invalid_spans.values()),
        "invalid_envelope": sum(invalid_envelopes.values()),
    }
    detail = {}
    for ext, items in sorted(by_ext.items()):
        items.sort()
        detail[ext] = {
            "chunks": counts[ext],
            "p95": items[int(len(items) * 0.95)] if items else 0,
            "max": items[-1] if items else 0,
            "invalid_spans": invalid_spans[ext],
            "invalid_envelope": invalid_envelopes[ext],
        }
    html = {
        "files": html_files,
        "chunks": html_stats["chunks"],
        "with_path": html_stats["with_path"],
        "correct": html_stats["correct"],
        "nonempty_rate": (
            round(html_stats["with_path"] / html_stats["chunks"], 4)
            if html_stats["chunks"]
            else 0.0
        ),
        "correct_rate": (
            round(html_stats["correct"] / html_stats["with_path"], 4)
            if html_stats["with_path"]
            else 0.0
        ),
    }
    summary["docx_path_good"] = docx_good
    summary["docx_chunks"] = docx_chunks
    summary["chunk_audit"] = {
        "documents": len(files),
        "chunks": audit_chunks_total,
        "numeric_failed_documents": numeric_failed,
        "numeric_missing_total": numeric_missing,
        "tables_without_header": tables_without_header,
        "section_coverage": (
            round(coverage_weighted / audit_chunks_total, 4)
            if audit_chunks_total
            else 0.0
        ),
        "section_correct": (
            round(correct_weighted / audit_chunks_total, 4)
            if audit_chunks_total
            else 0.0
        ),
        "warnings": dict(audit_warnings),
        "failures": audit_failures,
    }
    return summary | {"by_ext": detail, "html": html}, html


def csv_checks(corpus: Path) -> dict:
    loader = CsvLoader()
    chunker = FixedWindowChunker(ChunkPolicy())
    records = []
    total_missing = total_extra = 0
    for path in sorted(corpus.rglob("*.csv")):
        doc = loader.load(path)
        blocks = [b for b in doc.meta.get("blocks", []) if b.get("is_table")]
        chunks = chunker.chunk(doc)
        expected: Counter = Counter()
        actual: Counter = Counter()
        for index, block in enumerate(blocks):
            plan = plan_table(str(block.get("text") or ""), max_chars=100000)
            if plan is None:
                continue
            expected.update(
                number
                for line in plan.rows
                for number in NUM_RE.findall(line)
            )
            skip = {
                line for line in (plan.title, plan.header, plan.unit) if line
            }
            for chunk in chunks:
                if chunk.anchor.get("block_index") != index:
                    continue
                for line in chunk.text.split("\n"):
                    if line not in skip:
                        actual.update(NUM_RE.findall(line))
        missing = sum((expected - actual).values())
        extra = sum((actual - expected).values())
        total_missing += missing
        total_extra += extra
        records.append(
            {
                "name": path.name,
                "source_chars": sum(
                    len(str(block.get("text") or "")) for block in blocks
                ),
                "chunks": len(chunks),
                "max_chunk": max((len(chunk.text) for chunk in chunks), default=0),
                "header_chunks": sum(
                    1 for chunk in chunks if chunk.anchor.get("table_header")
                ),
                "numbers_expected": sum(expected.values()),
                "missing": missing,
                "extra": extra,
            }
        )
    return {
        "files": len(records),
        "total_chunks": sum(record["chunks"] for record in records),
        "total_missing": total_missing,
        "total_extra": total_extra,
        "records": records,
    }


def pdf_check(corpus: Path) -> dict:
    from finrag_saturn.adapters.parsers.pdf import PdfLoader  # noqa: PLC0415

    path = corpus / "01_年度报告" / "三一重工2025年年度报告.pdf"
    if not path.is_file():
        return {"skipped": "missing PDF"}
    doc = PdfLoader().load(path)
    chunks = FixedWindowChunker(ChunkPolicy()).chunk(doc)
    page2 = [
        chunk
        for chunk in chunks
        if (chunk.anchor.get("page_start") or 0) >= 2
    ]
    carry = sum(1 for chunk in page2 if chunk.anchor.get("section_path"))
    pages = {chunk.anchor.get("page_start") for chunk in chunks}
    page2_pages = {page for page in pages if page and page >= 2}
    full_pages = {
        page
        for page in page2_pages
        if all(
            chunk.anchor.get("section_path")
            for chunk in chunks
            if chunk.anchor.get("page_start") == page
        )
    }
    return {
        "chunks": len(chunks),
        "page2_chunks": len(page2),
        "page2_carry": carry,
        "page2_carry_rate": round(carry / len(page2), 4) if page2 else 0.0,
        "pages2": len(page2_pages),
        "full_pages2": len(full_pages),
        "max_anchor_bytes": max(
            (_json_size(chunk.anchor) for chunk in chunks), default=0
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--corpus",
        default=os.environ.get(
            "FINRAG_CORPUS_DIR",
            str(_local_paths.corpus_dir()),
        ),
    )
    parser.add_argument("--pdf", action="store_true", help="额外跑 PDF 年报（较慢）")
    args = parser.parse_args()
    corpus = Path(args.corpus)
    if not corpus.is_dir():
        raise SystemExit(f"语料目录不存在：{corpus}")
    contract, _ = contract_checks(corpus)
    result = {
        "corpus": str(corpus),
        "core": core_checks(),
        "contract": contract,
        "csv": csv_checks(corpus),
    }
    if args.pdf:
        result["pdf"] = pdf_check(corpus)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
