"""表格行组切分（P0-1/P0-4）：表头/单位/标题重复，行区间与源偏移可追溯。

行组文本是合成文本（可能重复表头/单位/标题），因此 anchor 用
``data_char_*``/``header_char_*``/``title_char_*`` 分别定位源行，并用
``char_exact`` 标记单 span 是否可还原文本；禁止把行组当作连续源切片。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from finrag_saturn.core.ingest.windows import split_windows

_UNIT_LINE_RE = re.compile(
    r"^[（(]?\s*(?:單位|单位|金額單位|金额单位)\s*[:：]?\s*"
    r"(?:人民币|港币|美元)?\s*"
    r"(?:元|万元|亿元|千元|百万元|美元|港元|%|％)?\s*[）)]?$"
)
_TITLE_ROW_MAX_CHARS = 30
_HEADER_CELL_MAX_CHARS = 12
# N2 硬切警告优先保留：截断/回退时不得被其它 warning 挤掉。
_WARNING_PRIORITY = ("protected_token_hard_cut",)
# §4.6-12 表头续行启发式：年份列名（2024年/2024E/2024H1/2024Q1）与
# 季度列名虽含数字，仍属表头而不是数值数据。
_YEAR_CELL_RE = re.compile(
    r"^(?:19|20)\d{2}\s*(?:年(?:度|末|初)?|[AE]|[Hh][12]|Q[1-4])?$"
)
_QUARTER_CELL_RE = re.compile(
    r"^(?:第?[1-4]\s*季度?|[Hh][12]|[Qq][1-4]|上半年|下半年)$"
)
_UNIT_HINTS = ("单位", "單位")


def cap_warnings(values, limit: int = 3) -> tuple[str, ...]:
    """去重并保留关键错误码：硬切警告优先，其余按出现顺序，最多 ``limit`` 条。"""
    unique = list(dict.fromkeys(str(value) for value in values if value))
    priority = [item for item in unique if item in _WARNING_PRIORITY]
    rest = [item for item in unique if item not in _WARNING_PRIORITY]
    return tuple((priority + rest)[:limit])


@dataclass(frozen=True)
class TablePlan:
    lines: list[str]
    title: str | None
    header: str | None
    unit: str | None
    data_start: int
    rows: list[str]
    row_offsets: list[tuple[int, int]]
    warnings: tuple[str, ...]
    header_offset: tuple[int, int] | None = None
    title_offset: tuple[int, int] | None = None
    unit_offset: tuple[int, int] | None = None


@dataclass(frozen=True)
class TablePiece:
    text: str
    # 无数据行（如仅表头+单位）时为 None：row_start 是 1-based 数据行号，
    # 0 不是合法值；data_char_* 只应指向数据行，不得回退到表头偏移。
    row_start: int | None
    row_end: int | None
    char_start: int
    char_end: int
    data_char_start: int | None
    data_char_end: int | None
    header_char_start: int
    header_char_end: int
    title_char_start: int | None
    title_char_end: int | None
    unit_char_start: int | None
    unit_char_end: int | None
    char_exact: bool
    cell_part: int | None
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _line_spans(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    lines = text.split("\n")
    spans: list[tuple[int, int]] = []
    offset = 0
    for line in lines:
        spans.append((offset, offset + len(line)))
        offset += len(line) + 1
    return lines, spans


def _truncate_header(header: str) -> str:
    cells = []
    for cell in header.split(" | "):
        if len(cell) > _HEADER_CELL_MAX_CHARS:
            cells.append(cell[:_HEADER_CELL_MAX_CHARS] + "…")
        else:
            cells.append(cell)
    return " | ".join(cells)


def _cell_is_header_like(cell: str) -> bool:
    """表头型单元格：无数字文本、年份/季度列名、单位标注（§4.6-12）。"""
    value = (
        unicodedata.normalize("NFKC", cell)
        .strip()
        .strip("()[]【】")
        .strip()
    )
    if not value:
        return True
    if _YEAR_CELL_RE.match(value) or _QUARTER_CELL_RE.match(value):
        return True
    if any(hint in value for hint in _UNIT_HINTS):
        return True
    return not re.search(r"\d", value)


def _line_has_data_cell(line: str) -> bool:
    return any(
        not _cell_is_header_like(cell) for cell in line.split(" | ")
    )


def _looks_like_multi_row_header(
    header_line: str, data_indices: list[int], lines: list[str]
) -> bool:
    """相邻的整行「无数据」行 + 后续才出现数值 → 疑似多行表头。

    只检查紧邻表头的前导数据行，且要求 pipe 数与表头一致；行内任意
    单元格带数值（非年份/单位）即视为普通数据行，不触发误报。
    """
    pipes = header_line.count(" | ")
    count = 0
    for index in data_indices:
        line = lines[index]
        if line.count(" | ") != pipes:
            break
        if not any(cell.strip() for cell in line.split(" | ")):
            break
        if _line_has_data_cell(line):
            break
        count += 1
    if count == 0:
        return False
    return any(
        _line_has_data_cell(lines[index])
        for index in data_indices[count:]
    )


def _has_unit_row_in_data(
    data_indices: list[int], lines: list[str]
) -> bool:
    """表内单位行（如某行仅 1-2 个单元格且含「单位」）→ 计划不确定。"""
    for index in data_indices:
        value = lines[index].strip()
        if _UNIT_LINE_RE.match(value):
            return True
        cells = [cell for cell in value.split(" | ") if cell.strip()]
        if len(cells) <= 2 and any(hint in value for hint in _UNIT_HINTS):
            if not any(
                not _cell_is_header_like(cell) for cell in cells
            ):
                return True
    return False


def plan_table(text: str, *, max_chars: int | None = None) -> TablePlan | None:
    """识别标题/表头/单位/数据行；无法可靠识别时返回带 warning 的计划或 None。"""
    lines, spans = _line_spans(text)
    nonempty = [i for i, line in enumerate(lines) if line.strip()]
    if not nonempty:
        return None

    header_index: int | None = None
    for index in nonempty[:5]:
        if " | " in lines[index]:
            header_index = index
            break
    if header_index is None:
        return None

    warnings: list[str] = []
    unit_index: int | None = None
    for index in range(max(0, header_index - 2), min(len(lines), header_index + 3)):
        if index == header_index or not lines[index].strip():
            continue
        if _UNIT_LINE_RE.match(lines[index].strip()):
            unit_index = index
            break

    before = [
        i for i in nonempty if i < header_index and i != unit_index
    ]
    title_index: int | None = None
    if before:
        candidate = before[-1]
        value = lines[candidate].strip()
        if " | " not in value and len(value) <= _TITLE_ROW_MAX_CHARS:
            title_index = candidate
    leftovers = [
        i
        for i in before
        if i != title_index and i != unit_index
    ]
    if leftovers:
        warnings.append("table_plan_uncertain")

    title = lines[title_index].strip() if title_index is not None else None
    unit = lines[unit_index].strip() if unit_index is not None else None
    header = lines[header_index].strip()
    overhead = sum(
        len(value) + 1 for value in (title, header, unit) if value
    )
    if max_chars is not None and overhead > max_chars * 0.6:
        truncated = _truncate_header(header)
        if truncated != header:
            header = truncated
            warnings.append("header_truncated")
            overhead = sum(
                len(value) + 1 for value in (title, header, unit) if value
            )
    if max_chars is not None and overhead >= max_chars:
        warnings.append("table_plan_uncertain")

    if "｜" in text:
        warnings.append("cell_sep_escaped")

    data_indices = [
        i
        for i in nonempty
        if i > header_index and i != unit_index
    ]
    # §4.6-12：多行表头或单位在表内时启发式不可靠，必须回退窗口。
    if _looks_like_multi_row_header(lines[header_index], data_indices, lines):
        warnings.append("table_plan_uncertain")
    if _has_unit_row_in_data(data_indices, lines):
        warnings.append("table_plan_uncertain")
    rows = [lines[i] for i in data_indices]
    row_offsets = [spans[i] for i in data_indices]
    data_start = data_indices[0] if data_indices else len(lines)

    return TablePlan(
        lines=lines,
        title=title,
        header=header,
        unit=unit,
        data_start=data_start,
        rows=rows,
        row_offsets=row_offsets,
        warnings=tuple(dict.fromkeys(warnings)),
        header_offset=spans[header_index],
        title_offset=spans[title_index] if title_index is not None else None,
        unit_offset=spans[unit_index] if unit_index is not None else None,
    )


def _piece_text(
    title: str | None, header: str | None, unit: str | None, data: list[str]
) -> str:
    parts = [value for value in (title, header, unit) if value]
    parts.extend(data)
    return "\n".join(parts)


def _make_piece(
    plan: TablePlan,
    data: list[str],
    row_start: int | None,
    row_end: int | None,
    data_char_start: int | None,
    data_char_end: int | None,
    *,
    cell_part: int | None = None,
    warnings: tuple[str, ...] = (),
    char_start: int | None = None,
    char_end: int | None = None,
) -> TablePiece:
    text = _piece_text(plan.title, plan.header, plan.unit, data)
    header_start, header_end = plan.header_offset or (0, 0)
    title_start, title_end = plan.title_offset or (None, None)
    unit_start, unit_end = plan.unit_offset or (None, None)
    starts = [
        value
        for value in (title_start, unit_start, header_start, data_char_start)
        if value is not None
    ]
    resolved_start = min(starts) if starts else 0
    ends = [
        value
        for value in (title_end, unit_end, header_end, data_char_end)
        if value is not None
    ]
    resolved_end = max(ends) if ends else 0
    if char_start is not None:
        resolved_start = char_start
    if char_end is not None:
        resolved_end = char_end
    # char_exact 由调用方用源文本校验；这里先填 False，避免误判。
    return TablePiece(
        text=text,
        row_start=row_start,
        row_end=row_end,
        char_start=resolved_start,
        char_end=resolved_end,
        data_char_start=data_char_start,
        data_char_end=data_char_end,
        header_char_start=header_start,
        header_char_end=header_end,
        title_char_start=title_start,
        title_char_end=title_end,
        unit_char_start=unit_start,
        unit_char_end=unit_end,
        char_exact=False,
        cell_part=cell_part,
        warnings=cap_warnings(warnings),
    )


def _with_char_exact(text: str, piece: TablePiece) -> TablePiece:
    exact = text[piece.char_start : piece.char_end].strip() == piece.text
    if exact == piece.char_exact:
        return piece
    return TablePiece(
        text=piece.text,
        row_start=piece.row_start,
        row_end=piece.row_end,
        char_start=piece.char_start,
        char_end=piece.char_end,
        data_char_start=piece.data_char_start,
        data_char_end=piece.data_char_end,
        header_char_start=piece.header_char_start,
        header_char_end=piece.header_char_end,
        title_char_start=piece.title_char_start,
        title_char_end=piece.title_char_end,
        unit_char_start=piece.unit_char_start,
        unit_char_end=piece.unit_char_end,
        char_exact=exact,
        cell_part=piece.cell_part,
        warnings=piece.warnings,
    )


def _split_row_cells(
    plan: TablePlan,
    row: str,
    row_no: int,
    row_span: tuple[int, int],
    *,
    overhead: int,
    max_chars: int,
    base_warnings: tuple[str, ...],
) -> list[TablePiece]:
    """单行超限：按单元格切分，label 重复，cell_part 递增（P1-9）。"""
    budget = max(1, max_chars - overhead)
    cells = row.split(" | ")
    pieces: list[TablePiece] = []
    part = 0

    def push(part_text: str, warn: tuple[str, ...]) -> None:
        nonlocal part
        part += 1
        pieces.append(
            _make_piece(
                plan,
                [part_text],
                row_no,
                row_no,
                row_span[0],
                row_span[1],
                cell_part=part,
                warnings=base_warnings + warn + ("cell_split",),
            )
        )

    if len(cells) == 1:
        slices = split_windows(row, size=budget, overlap=0, base_offset=0)
        for slice_piece in slices:
            push(slice_piece.text, ("single_cell_split",) + slice_piece.warning)
        return pieces or []

    label = cells[0]
    if len(label) + 4 > budget:
        # 首列 label 本身逼近预算：重复 label 必然超限，整行按窗口切分，
        # 数据不丢且每片仍 ≤ max_chars。
        slices = split_windows(row, size=budget, overlap=0, base_offset=0)
        for slice_piece in slices:
            push(slice_piece.text, ("single_cell_split",) + slice_piece.warning)
        return pieces

    current: list[str] = [label]
    current_len = len(label)

    def flush() -> None:
        nonlocal current, current_len
        if len(current) > 1:
            push(" | ".join(current), ())
        current = [label]
        current_len = len(label)

    for cell in cells[1:]:
        added = len(cell) + 3  # " | " + cell
        if current_len + added <= budget:
            current.append(cell)
            current_len += added
            continue
        flush()
        if len(label) + 3 + len(cell) <= budget:
            current = [label, cell]
            current_len = len(label) + 3 + len(cell)
            continue
        # 单个单元格超预算：切 cell，每片重复 label。
        cell_budget = max(1, budget - len(label) - 3)
        slices = split_windows(cell, size=cell_budget, overlap=0, base_offset=0)
        for slice_piece in slices:
            push(
                f"{label} | {slice_piece.text}",
                ("single_cell_split",) + slice_piece.warning,
            )
    flush()
    return pieces


def split_table(
    text: str,
    *,
    max_rows: int,
    max_chars: int,
    plan: TablePlan | None = None,
) -> list[TablePiece]:
    """按行组切分表格；整表在字符预算内时原样返回（880 字兼容）。"""
    plan = plan or plan_table(text, max_chars=max_chars)
    if plan is None or plan.header is None:
        return []
    max_rows = max(1, max_rows)
    max_chars = max(1, max_chars)

    if len(text) <= max_chars:
        header_start, header_end = plan.header_offset or (0, 0)
        has_rows = bool(plan.row_offsets)
        # 无数据行时 data_char_* 必须缺省：回退到表头偏移会伪造“数据区间”。
        first_start = plan.row_offsets[0][0] if has_rows else None
        last_end = plan.row_offsets[-1][1] if has_rows else None
        starts = [
            value
            for value in (
                plan.title_offset[0] if plan.title_offset else None,
                plan.unit_offset[0] if plan.unit_offset else None,
                header_start,
                first_start,
            )
            if value is not None
        ]
        # 包络必须覆盖标题/单位/表头/数据全部源行：无数据行时 unit 也在
        # 表头之后（如仅有表头+单位的表），不能只看 header_end。
        ends = [
            value
            for value in (
                plan.title_offset[1] if plan.title_offset else None,
                plan.unit_offset[1] if plan.unit_offset else None,
                last_end,
                header_end,
            )
            if value is not None
        ]
        char_start = min(starts) if starts else 0
        char_end = max(ends) if ends else 0
        piece = TablePiece(
            text=text,
            row_start=1 if has_rows else None,
            row_end=len(plan.rows) if has_rows else None,
            char_start=char_start,
            char_end=char_end,
            data_char_start=first_start,
            data_char_end=last_end,
            header_char_start=header_start,
            header_char_end=header_end,
            title_char_start=plan.title_offset[0] if plan.title_offset else None,
            title_char_end=plan.title_offset[1] if plan.title_offset else None,
            unit_char_start=plan.unit_offset[0] if plan.unit_offset else None,
            unit_char_end=plan.unit_offset[1] if plan.unit_offset else None,
            char_exact=text[char_start:char_end].strip() == text,
            cell_part=None,
            warnings=plan.warnings,
        )
        return [piece]

    header_start, header_end = plan.header_offset or (0, 0)
    overhead = sum(
        len(value) + 1
        for value in (plan.title, plan.header, plan.unit)
        if value
    )
    if overhead >= max_chars:
        return []

    pieces: list[TablePiece] = []
    group: list[str] = []
    group_rows: list[int] = []
    group_spans: list[tuple[int, int]] = []
    group_len = overhead

    def flush() -> None:
        nonlocal group, group_rows, group_spans, group_len
        if not group_rows:
            return
        row_start, row_end = group_rows[0], group_rows[-1]
        data_start = group_spans[0][0]
        data_end = group_spans[-1][1]
        pieces.append(
            _with_char_exact(
                text,
                _make_piece(
                    plan,
                    group,
                    row_start,
                    row_end,
                    data_start,
                    data_end,
                    warnings=plan.warnings,
                ),
            )
        )
        group = []
        group_rows = []
        group_spans = []
        group_len = overhead

    for row_no, (row, span) in enumerate(
        zip(plan.rows, plan.row_offsets), start=1
    ):
        row_len = len(row) + 1
        if group and (
            len(group_rows) >= max_rows or group_len + row_len > max_chars
        ):
            flush()
        if row_len > max_chars - overhead:
            flush()
            pieces.extend(
                _split_row_cells(
                    plan,
                    row,
                    row_no,
                    span,
                    overhead=overhead,
                    max_chars=max_chars,
                    base_warnings=plan.warnings,
                )
            )
            continue
        group.append(row)
        group_rows.append(row_no)
        group_spans.append(span)
        group_len += row_len
    flush()
    return pieces
