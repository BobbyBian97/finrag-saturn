"""切片（F-02）：结构感知 + token 预算 + 表格行组 + anchor 契约。

设计要点（P0-1/P0-2/P0-4）：

- 结构切分只依赖文本块与解析器写入的 ``section_path``/``clause``；块间
  ``running_path``/``running_clause`` 是**单次 chunk() 的局部变量**，禁止
  存到实例上（异步流水线串行处理多文档，T-CHK-09）。
- 正文切片优先落在标题/条款边界；超长 span 内部才允许 overlap。
- 表格按行组切分，重复标题/表头/单位；表格永不与正文合并。
- anchor 只写 JSON 字段，兼容既有 ``chunks.anchor TEXT``。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from finrag_saturn.core.ingest.context import prefix_for
from finrag_saturn.core.ingest.headings import SectionSpan, split_sections
from finrag_saturn.core.ingest.tables import cap_warnings, plan_table, split_table
from finrag_saturn.core.ingest.tokens import PREFIX_RESERVE_CHARS, effective_chars
from finrag_saturn.core.ingest.windows import split_windows
from finrag_saturn.core.protocols import Chunker
from finrag_saturn.types import Chunk, ChunkPolicy, Document

# 切片优先在句读边界截断（中文金融文本为主）；保留旧常量供外部参考。
_BOUNDARY_CHARS = "。！？；\n.!?;"

_ANCHOR_MAX_BYTES = 2048
_FRAGMENT_SPAN_LIMIT = 8
# anchor 超限时的截断顺序（§3.2）。
_ANCHOR_TRUNCATE_ORDER = (
    "table_header",
    "table_unit",
    "table_title",
    "source_uri",
    "format",
    "title",
    "sheet",
    "section_path",
)


@dataclass
class _Draft:
    """切片中间态：携带源 span 与表格契约字段，供 _to_chunk 透传。"""

    text: str
    page: int | None
    section: str | None
    section_path: tuple[str, ...]
    clause: str | None
    is_table: bool
    block_index: int
    char_start: int
    char_end: int
    char_exact: bool = True
    fragment_spans: list[tuple[int, int]] | None = None
    sheet: str | None = None
    table_title: str | None = None
    table_header: str | None = None
    table_unit: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    cell_part: int | None = None
    data_char_start: int | None = None
    data_char_end: int | None = None
    header_char_start: int | None = None
    header_char_end: int | None = None
    title_char_start: int | None = None
    title_char_end: int | None = None
    unit_char_start: int | None = None
    unit_char_end: int | None = None
    warnings: tuple[str, ...] = ()


def _split_text(text: str, policy: ChunkPolicy) -> list[str]:
    """旧接口薄封装：固定窗口 + 句读回退 + 数字守卫（见 windows）。"""
    size = max(policy.size, 1)
    return [
        piece.text
        for piece in split_windows(text, size=size, overlap=policy.overlap)
    ]


def _text_drafts(
    text: str,
    block_index: int,
    block: dict,
    seed_path: tuple[str, ...],
    seed_clause: str | None,
    policy: ChunkPolicy,
    window: int,
) -> tuple[list[_Draft], tuple[str, ...], str | None]:
    """正文块 → 标题/条款 span → 窗口切片。"""
    spans = split_sections(
        text,
        seed_path=seed_path,
        seed_clause=seed_clause,
        enabled=policy.structure_enable,
    )
    if not spans:
        spans = [
            SectionSpan(text, 0, len(text), tuple(seed_path), seed_clause)
        ]

    drafts: list[_Draft] = []
    page = block.get("page")
    for span in spans:
        cleaned = span.text.strip()
        if not cleaned:
            continue
        lead = len(span.text) - len(span.text.lstrip())
        section = (
            span.section_path[-1] if span.section_path else block.get("section")
        )
        if len(cleaned) <= window:
            drafts.append(
                _Draft(
                    text=cleaned,
                    page=page,
                    section=section,
                    section_path=span.section_path,
                    clause=span.clause,
                    is_table=False,
                    block_index=block_index,
                    char_start=span.char_start + lead,
                    char_end=span.char_end,
                    char_exact=True,
                )
            )
            continue
        for piece in split_windows(
            cleaned,
            size=window,
            overlap=policy.overlap,
            base_offset=span.char_start + lead,
        ):
            drafts.append(
                _Draft(
                    text=piece.text,
                    page=page,
                    section=section,
                    section_path=span.section_path,
                    clause=span.clause,
                    is_table=False,
                    block_index=block_index,
                    char_start=piece.char_start,
                    char_end=piece.char_end,
                    char_exact=True,
                    warnings=piece.warning,
                )
            )
    return drafts, spans[-1].section_path, spans[-1].clause


def _table_drafts(
    text: str,
    block_index: int,
    block: dict,
    seed_path: tuple[str, ...],
    policy: ChunkPolicy,
    table_budget: int,
    fallback_window: int,
) -> list[_Draft]:
    """表格块 → 行组切片；回退分支保留 warning（N1）。"""
    page = block.get("page")
    sheet = block.get("sheet")
    section = block.get("section") or sheet
    clause = block.get("clause")
    clause = clause if isinstance(clause, str) and clause else None
    lead = len(text) - len(text.lstrip())
    drafts: list[_Draft] = []

    def window_fallback(
        budget: int, overlap: int, extra: tuple[str, ...]
    ) -> list[_Draft]:
        pieces = split_windows(
            text.strip(), size=budget, overlap=overlap, base_offset=lead
        )
        return [
            _Draft(
                text=piece.text,
                page=page,
                section=section,
                section_path=seed_path,
                clause=clause,
                is_table=True,
                block_index=block_index,
                char_start=piece.char_start,
                char_end=piece.char_end,
                char_exact=True,
                sheet=sheet,
                warnings=extra + piece.warning,
            )
            for piece in pieces
        ]

    if not policy.keep_table_whole:
        # 应急回退（P1-6）：旧窗口行为，不写表头/行区间字段。
        # m-07：窗口不得突破正文/表格 token 预算（低 max_tokens 时尤为关键）。
        return window_fallback(
            min(max(fallback_window, 1), table_budget),
            policy.overlap,
            (),
        )

    plan = plan_table(text, max_chars=table_budget)
    if plan is None:
        return window_fallback(
            table_budget, 0, ("table_plan_uncertain",)
        )
    if plan.header is None or "table_plan_uncertain" in plan.warnings:
        # §4.6 规则 12：表头/单位/标题启发式无把握时必须回退窗口，
        # 避免表头前的说明行在行组切分中被丢弃。
        warnings = plan.warnings or ("table_plan_uncertain",)
        return window_fallback(table_budget, 0, warnings)

    pieces = split_table(
        text,
        max_rows=policy.table_max_rows,
        max_chars=table_budget,
        plan=plan,
    )
    if not pieces:
        return window_fallback(table_budget, 0, ("table_plan_uncertain",))

    for piece in pieces:
        drafts.append(
            _Draft(
                text=piece.text,
                page=page,
                section=section,
                section_path=seed_path,
                clause=clause,
                is_table=True,
                block_index=block_index,
                char_start=piece.char_start,
                char_end=piece.char_end,
                char_exact=piece.char_exact,
                sheet=sheet,
                table_title=plan.title,
                table_header=plan.header,
                table_unit=plan.unit,
                row_start=piece.row_start,
                row_end=piece.row_end,
                cell_part=piece.cell_part,
                data_char_start=piece.data_char_start,
                data_char_end=piece.data_char_end,
                header_char_start=piece.header_char_start,
                header_char_end=piece.header_char_end,
                title_char_start=piece.title_char_start,
                title_char_end=piece.title_char_end,
                unit_char_start=piece.unit_char_start,
                unit_char_end=piece.unit_char_end,
                warnings=piece.warnings,
            )
        )
    return drafts


def _merge_fragments(
    drafts: list[_Draft], policy: ChunkPolicy, merge_cap: int
) -> list[_Draft]:
    """短片段合并（P0-4/P1-5）：同一 block 内同 page/路径/条款，不跨表格。

    M-02：block_index/char span/fragment_spans 都是块内坐标，跨 block 合并会
    使 anchor 不可解析，因此合并必须限定在同一块内。
    """
    merged: list[_Draft] = []
    for draft in drafts:
        can_merge = (
            len(draft.text) < policy.min_chunk_chars
            and bool(merged)
            and not draft.is_table
            and not merged[-1].is_table
            and draft.block_index == merged[-1].block_index
            and draft.page == merged[-1].page
            and draft.section_path == merged[-1].section_path
            and draft.clause == merged[-1].clause
            and len(merged[-1].text) + 1 + len(draft.text) <= merge_cap
        )
        if not can_merge:
            merged.append(draft)
            continue

        prev = merged[-1]
        spans = prev.fragment_spans or [(prev.char_start, prev.char_end)]
        extra: tuple[str, ...] = ()
        if len(spans) < _FRAGMENT_SPAN_LIMIT:
            spans = [*spans, (draft.char_start, draft.char_end)]
        else:
            extra = ("fragments_truncated",)
        prev.text = f"{prev.text}\n{draft.text}"
        prev.char_end = draft.char_end
        prev.char_exact = False
        prev.fragment_spans = spans
        prev.warnings = cap_warnings(prev.warnings + draft.warnings + extra)
    return merged


def _cap(value: object, limit: int) -> str:
    return str(value or "")[:limit]


def _cap_source_uri(value: object) -> str:
    """超长 source_uri 保留可读尾段 + 哈希前缀（§3.2）。"""
    text = str(value or "")
    if len(text) <= 200:
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"{digest}…{text[-(200 - len(digest) - 1):]}"


def _anchor_size(anchor: dict) -> int:
    payload = json.dumps(
        anchor, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return len(payload)


def _halve_anchor_value(key: str, value: object) -> object | None:
    if key == "section_path" and isinstance(value, list):
        trimmed = [_cap(item, max(1, len(str(item)) // 2)) for item in value]
        if trimmed != value:
            return trimmed
        return value[:-1] if len(value) > 1 else None
    if isinstance(value, str) and len(value) > 1:
        return value[: max(1, len(value) // 2)]
    return None


def _finalize_anchor(anchor: dict) -> dict:
    """按字段 cap 后校验 UTF-8 JSON ≤2048B，超限折半截断（§3.2）。

    M-01：warnings 与其它字段共用同一预算。一旦需要截断，先把最终
    ``anchor_truncated``（warnings ≤3、硬切警告优先）写回 anchor，再从
    该状态进入截断循环并反复测长，确保任何删除/追加之后严格 ≤2048B。
    """
    if _anchor_size(anchor) <= _ANCHOR_MAX_BYTES:
        return anchor

    warnings = [
        str(item)
        for item in anchor.get("warnings", [])
        if item and item != "anchor_truncated"
    ]
    # 预留 anchor_truncated：硬切警告优先保留（N2），总量仍 ≤3 条。
    anchor["warnings"] = [
        *cap_warnings(warnings, limit=2),
        "anchor_truncated",
    ]

    while _anchor_size(anchor) > _ANCHOR_MAX_BYTES:
        changed = False
        for key in _ANCHOR_TRUNCATE_ORDER:
            value = anchor.get(key)
            if not value:
                continue
            halved = _halve_anchor_value(key, value)
            if halved is None or halved == value:
                continue
            anchor[key] = halved
            changed = True
            if _anchor_size(anchor) <= _ANCHOR_MAX_BYTES:
                break
        if not changed:
            for key in ("table_header", "table_unit", "table_title", "sheet",
                        "format", "section_path", "clause"):
                if key in anchor:
                    del anchor[key]
                    changed = True
                    break
        if not changed:
            break
    # 极端输入下 warnings 自身撑满预算：最后收缩，仍保证硬上限。
    if _anchor_size(anchor) > _ANCHOR_MAX_BYTES:
        anchor["warnings"] = ["anchor_truncated"]
    if _anchor_size(anchor) > _ANCHOR_MAX_BYTES:
        anchor.pop("warnings", None)
    return anchor


def _to_chunk(
    draft: _Draft, doc: Document, seq: int, *, prefix_enabled: bool
) -> Chunk:
    anchor: dict = {
        "title": _cap(doc.title, 80),
        "source_uri": _cap_source_uri(doc.source_uri),
        "format": _cap(doc.format, 40),
        "strategy_version": 2,
        "block_index": draft.block_index,
        "block_kind": "table" if draft.is_table else "text",
        "char_start": draft.char_start,
        "char_end": draft.char_end,
        "char_exact": draft.char_exact,
    }
    if draft.section_path:
        # 保留最深 4 层：浅层文档标题可丢，最近章节定位不能丢。
        anchor["section_path"] = [
            _cap(item, 40) for item in draft.section_path[-4:]
        ]
    if draft.clause:
        anchor["clause"] = _cap(draft.clause, 40)
    if draft.page is not None:
        anchor["page_start"] = draft.page
    if draft.is_table:
        for key, value, limit in (
            ("sheet", draft.sheet, 40),
            ("table_title", draft.table_title, 40),
            ("table_header", draft.table_header, 200),
            ("table_unit", draft.table_unit, 120),
        ):
            if value is not None and value != "":
                anchor[key] = _cap(value, limit)
        for key, value in (
            ("row_start", draft.row_start),
            ("row_end", draft.row_end),
            ("cell_part", draft.cell_part),
            ("data_char_start", draft.data_char_start),
            ("data_char_end", draft.data_char_end),
            ("header_char_start", draft.header_char_start),
            ("header_char_end", draft.header_char_end),
            ("title_char_start", draft.title_char_start),
            ("title_char_end", draft.title_char_end),
            ("unit_char_start", draft.unit_char_start),
            ("unit_char_end", draft.unit_char_end),
        ):
            if value is not None:
                anchor[key] = value
    if draft.fragment_spans:
        anchor["fragment_spans"] = [
            [start, end] for start, end in draft.fragment_spans
        ]
    if prefix_enabled:
        # 先写入以便参与 2048B 预算；finalize 之后再按“前缀实际非空”回退（m-06）。
        anchor["context_version"] = 1
    warnings = list(cap_warnings(draft.warnings))
    if warnings:
        anchor["warnings"] = warnings
    anchor = _finalize_anchor(anchor)
    chunk = Chunk(
        id=f"{doc.id}-{seq:04d}",
        doc_id=doc.id,
        seq=seq,
        text=draft.text,
        page=draft.page,
        section=draft.section,
        anchor=anchor,
        is_table=draft.is_table,
    )
    if prefix_enabled and not prefix_for(chunk, prefix_enabled=True):
        # m-06：空前缀（空 title/路径/条款等）不得标记 context_version=1。
        anchor.pop("context_version", None)
    return chunk


class FixedWindowChunker(Chunker):
    """固定窗口 + 重叠切片（一期默认），叠加结构/表格/token 预算改造。"""

    def __init__(self, policy: ChunkPolicy | None = None) -> None:
        self.policy = policy or ChunkPolicy()

    def chunk(
        self, doc: Document, *, policy: ChunkPolicy | None = None
    ) -> list[Chunk]:
        p = policy or self.policy
        prefix_reserve = (
            PREFIX_RESERVE_CHARS if p.context_prefix_enable else 0
        )
        budget_kwargs = {
            "chars_per_token": p.chars_per_token,
            "safety": p.token_safety,
        }
        narrative_budget = effective_chars(
            p.max_tokens,
            reserve_prefix_chars=prefix_reserve,
            **budget_kwargs,
        )
        window = min(max(p.size, 1), narrative_budget)
        if window <= 0:
            raise ValueError(
                "effective_chars<=0；请提高 ChunkPolicy.max_tokens 或关闭前缀预留"
            )
        table_budget = effective_chars(
            p.table_max_tokens,
            reserve_prefix_chars=prefix_reserve,
            **budget_kwargs,
        )
        if table_budget <= 0:
            raise ValueError(
                "effective_chars<=0；请提高 ChunkPolicy.table_max_tokens"
            )
        merge_cap = min(p.size * 2, narrative_budget)

        blocks = doc.meta.get("blocks") or []
        if not blocks:
            blocks = [
                {
                    "text": str(doc.meta.get("text") or "").strip(),
                    "page": None,
                    "section": None,
                    "is_table": False,
                }
            ]

        drafts: list[_Draft] = []
        # 文档级 running 状态：仅在本 chunk() 内有效（T-CHK-09）。
        running_path: tuple[str, ...] = ()
        running_clause: str | None = None
        for block_index, block in enumerate(blocks):
            text = str(block.get("text") or "")
            if not text.strip():
                continue
            block_path = tuple(
                block.get("section_path")
                or (
                    [block["section"]]
                    if block.get("section")
                    else ()
                )
            )
            seed_path = block_path or running_path
            seed_clause = block.get("clause") or running_clause
            if block.get("is_table"):
                drafts.extend(
                    _table_drafts(
                        text,
                        block_index,
                        block,
                        seed_path,
                        p,
                        table_budget,
                        window,
                    )
                )
                # 表格不改变 running_path/running_clause。
                continue
            new_drafts, last_path, last_clause = _text_drafts(
                text,
                block_index,
                block,
                seed_path,
                seed_clause,
                p,
                window,
            )
            drafts.extend(new_drafts)
            running_path, running_clause = last_path, last_clause

        merged = _merge_fragments(drafts, p, merge_cap)
        return [
            _to_chunk(
                draft,
                doc,
                seq,
                prefix_enabled=p.context_prefix_enable,
            )
            for seq, draft in enumerate(merged)
        ]


class SemanticChunker:
    """语义切片（二期增强，结构感知）。"""

    def chunk(
        self, doc: Document, *, policy: ChunkPolicy | None = None
    ) -> list[Chunk]:
        raise NotImplementedError("二期实现（FRS-RA-003 第 13 章）")
