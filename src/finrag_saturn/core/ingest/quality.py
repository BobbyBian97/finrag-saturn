"""接入前切片质量审计（P0-6，阶段 2）。

在 ``IngestService.process`` 删除旧切片之前执行：数值多重集缺失视为失败，
表头缺失/章节覆盖不足只写入审计 warning，不阻断接入。

数值归一化必须源与输出共用同一函数：排除首列行标签、跳过表标题/表头/
单位脚手架，避免“只扣输出表头”造成假缺失（P1-7）。
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from finrag_saturn.core.ingest.context import prefix_for
from finrag_saturn.core.ingest.tables import TablePlan, plan_table
from finrag_saturn.core.ingest.tokens import estimate_tokens
from finrag_saturn.types import Chunk, ChunkPolicy, Document

_NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")
_TOC_LABEL_BAD = re.compile(r"^(?:目\s*录|目次|toc)$", re.IGNORECASE)
_TOC_PAGE_RE = re.compile(r"(?:\.{3,}|…{2,}|·{3,}|\t|\s{2,})\s*\d+\s*$")
_MAX_SAMPLE = 20


@dataclass
class ChunkAudit:
    """单文档切片审计结果；字段可直接写入 DOC_UPLOAD 审计 detail。"""

    chunk_count: int = 0
    max_tokens: int = 0
    max_chars: int = 0
    table_chunks: int = 0
    tables_without_header: int = 0
    section_coverage: float = 0.0
    section_correct: float = 0.0
    numeric_multiset_ok: bool = True
    numeric_missing_count: int = 0
    missing_numeric: list[str] = field(default_factory=list)
    extra_numeric: list[str] = field(default_factory=list)
    repeated_labels: int = 0
    numeric_expected: int = 0
    numeric_found: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _numbers(line: str) -> Counter[str]:
    return Counter(_NUMBER_RE.findall(line))


def _split_row(line: str) -> tuple[str | None, list[str]]:
    """按单元格拆行并排除首列行标签；单列行视为纯数值。"""
    cells = [cell.strip() for cell in line.split(" | ")]
    if len(cells) > 1:
        return cells[0], cells[1:]
    return None, cells


def numeric_multiset_from_rows(
    rows: Sequence[str],
    *,
    exclude_label: bool = True,
) -> tuple[Counter[str], Counter[str]]:
    """源/输出共用的数值多重集：返回 (数值计数, 首列标签计数)。

    ``exclude_label=False`` 用于行组回退后的窗口块：此时一行的第一段
    未必是标签列（可能从行中间开始），排除首列会把真实数值误判为缺失。
    """
    numbers: Counter[str] = Counter()
    labels: Counter[str] = Counter()
    for row in rows:
        if not row.strip():
            continue
        if exclude_label:
            label, cells = _split_row(row)
            if label is not None:
                labels[label] += 1
        else:
            cells = [cell.strip() for cell in row.split(" | ")]
        for cell in cells:
            numbers.update(_numbers(cell))
    return numbers, labels


def _scaffolding(*values: str | None) -> set[str]:
    return {value.strip() for value in values if value and value.strip()}


def _block_plan(block: dict[str, Any]) -> TablePlan | None:
    text = str(block.get("text") or "")
    return plan_table(text) if text.strip() else None


def _path_good(path: object) -> bool:
    if not isinstance(path, (list, tuple)) or not path:
        return False
    compact = [str(item).strip() for item in path]
    if any(not item for item in compact):
        return False
    if any(left == right for left, right in zip(compact, compact[1:])):
        return False
    for item in compact:
        merged = "".join(item.split()).lower()
        if merged.startswith("toc") or _TOC_LABEL_BAD.match(merged):
            return False
        if _TOC_PAGE_RE.search(item):
            return False
    return True


def _chunk_budget_text(chunk: Chunk, *, prefix_enabled: bool) -> str:
    prefix = prefix_for(chunk, prefix_enabled=prefix_enabled)
    return f"{prefix}\n{chunk.text}" if prefix else chunk.text


def audit_chunks(
    doc: Document,
    chunks: Sequence[Chunk],
    *,
    policy: ChunkPolicy | None = None,
) -> ChunkAudit:
    """审计单个文档的切片；数值多重集缺失是唯一阻断项。"""
    policy = policy or ChunkPolicy()
    blocks = doc.meta.get("blocks") or []
    table_blocks = {
        index: block
        for index, block in enumerate(blocks)
        if isinstance(block, dict)
        and block.get("is_table")
        and str(block.get("text") or "").strip()
    }

    expected: Counter[str] = Counter()
    source_labels: Counter[str] = Counter()
    plans: dict[int, TablePlan | None] = {}
    tables_without_header = 0
    for index, block in table_blocks.items():
        plan = _block_plan(block)
        plans[index] = plan
        if plan is None or plan.header is None:
            tables_without_header += 1
            continue
        # 源侧同样剔除与标题/表头/单位完全相等的行：复杂报表会在数据区
        # 重复表头并再次出现年份（P1-7 共用归一化，不能只扣输出）。
        skip = _scaffolding(plan.title, plan.header, plan.unit)
        rows = [row for row in plan.rows if row.strip() not in skip]
        block_numbers, block_labels = numeric_multiset_from_rows(rows)
        expected.update(block_numbers)
        source_labels.update(block_labels)

    actual: Counter[str] = Counter()
    output_labels: Counter[str] = Counter()
    table_chunks = 0
    for chunk in chunks:
        if chunk.is_table or chunk.anchor.get("block_kind") == "table":
            table_chunks += 1
        block_index = chunk.anchor.get("block_index")
        if not isinstance(block_index, int) or block_index not in table_blocks:
            continue
        plan = plans.get(block_index)
        skip = _scaffolding(
            chunk.anchor.get("table_title"),
            chunk.anchor.get("table_header"),
            chunk.anchor.get("table_unit"),
            plan.title if plan else None,
            plan.header if plan else None,
            plan.unit if plan else None,
        )
        rows = [
            line
            for line in chunk.text.splitlines()
            if line.strip() and line.strip() not in skip
        ]
        # 只有带表头的结构化行组才能可靠认定“首列是标签”；回退窗口块
        # 可能从行中间开始，首列可能是正文，必须统计全部单元格。
        structured = bool(chunk.anchor.get("table_header"))
        chunk_numbers, chunk_labels = numeric_multiset_from_rows(
            rows, exclude_label=structured
        )
        actual.update(chunk_numbers)
        output_labels.update(chunk_labels)

    missing = expected - actual
    extra = actual - expected
    missing_count = sum(missing.values())
    repeated_labels = sum(
        max(0, count - source_labels[label])
        for label, count in output_labels.items()
    )

    total = len(chunks)
    with_path = sum(1 for chunk in chunks if chunk.anchor.get("section_path"))
    correct = sum(
        1 for chunk in chunks if _path_good(chunk.anchor.get("section_path"))
    )
    max_chars = max((len(chunk.text) for chunk in chunks), default=0)
    max_tokens = max(
        (
            estimate_tokens(
                _chunk_budget_text(
                    chunk, prefix_enabled=policy.context_prefix_enable
                )
            )
            for chunk in chunks
        ),
        default=0,
    )

    warnings: list[str] = []
    if missing_count:
        warnings.append(f"numeric_missing:{missing_count}")
    if tables_without_header:
        warnings.append(f"table_header_missing:{tables_without_header}")
    coverage = with_path / total if total else 0.0
    if total and coverage < 0.8:
        warnings.append(f"section_coverage_low:{coverage:.3f}")
    if repeated_labels:
        warnings.append(f"repeated_labels:{repeated_labels}")
    if max_tokens > policy.max_tokens and max_tokens > policy.table_max_tokens:
        warnings.append(f"max_tokens_over_budget:{max_tokens}")

    return ChunkAudit(
        chunk_count=total,
        max_tokens=max_tokens,
        max_chars=max_chars,
        table_chunks=table_chunks,
        tables_without_header=tables_without_header,
        section_coverage=round(coverage, 4),
        section_correct=round(correct / total, 4) if total else 0.0,
        numeric_multiset_ok=missing_count == 0,
        numeric_missing_count=missing_count,
        missing_numeric=sorted(missing.elements())[:_MAX_SAMPLE],
        extra_numeric=sorted(extra.elements())[:_MAX_SAMPLE],
        repeated_labels=repeated_labels,
        numeric_expected=sum(expected.values()),
        numeric_found=sum(actual.values()),
        warnings=warnings,
    )
