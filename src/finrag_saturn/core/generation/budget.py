"""生成端上下文预算与相邻窗口去重（P0-5，阶段 2）。

检索 rerank/top_k 之后、提示词渲染之前调用：

- ``fit_hits``：按排名装入候选，字符预算 = 原文 + 前缀预留 + 定界符；
  至少保留 1 条，单条超预算时只截断提示词渲染文本，不改写 chunk。
- ``dedup_overlap``：仅裁剪相邻同文档/同块/同章节窗口的重复前缀，
  引用（Citation）仍对应原 chunk 全文。

前缀长度用 ``PREFIX_RESERVE_CHARS`` 作为上界；关闭前缀时预算更宽松。
本模块只做纯函数变换，不依赖 Settings/存储。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from finrag_saturn.core.ingest.tokens import PREFIX_RESERVE_CHARS
from finrag_saturn.core.ingest.windows import split_windows
from finrag_saturn.types import RetrievalHit

# "[n] " + 两条资料之间的 "\n\n"（按 4 位编号保守放宽）。
_DELIMITER_RESERVE = 8
# 文本重合至少达到该长度才裁剪，避免把巧合的句读当重叠。
_MIN_OVERLAP = 8
# 文本兜底匹配的最大回看长度；正常窗口重叠远小于该值。
_MAX_OVERLAP = 512


@dataclass(frozen=True)
class FittedContext:
    """预算裁剪结果：hits 与 render_texts 一一对应，引用仍用原 chunk。"""

    hits: list[RetrievalHit]
    render_texts: list[str]
    dropped: int = 0
    clipped: int = 0
    chars: int = 0


def _overhead(prefix_enabled: bool) -> int:
    return _DELIMITER_RESERVE + (
        PREFIX_RESERVE_CHARS if prefix_enabled else 0
    )


def _clip_text(text: str, limit: int) -> str:
    """按窗口规则截断渲染文本；切点尽量落在数字 token 之外。"""
    limit = max(0, int(limit))
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"[:limit]
    size = max(1, limit - 1)
    pieces = split_windows(text, size=size, overlap=0)
    head = pieces[0].text if pieces else text[:size]
    return (head[:size] + "…")[:limit]


def _same_window_family(prev: RetrievalHit, cur: RetrievalHit) -> bool:
    """仅对同一源块的连续窗口（char_exact）做重叠裁剪。"""
    a = prev.chunk.anchor or {}
    b = cur.chunk.anchor or {}
    if prev.chunk.doc_id != cur.chunk.doc_id:
        return False
    if prev.chunk.is_table or cur.chunk.is_table:
        return False
    block = a.get("block_index")
    if not isinstance(block, int) or block != b.get("block_index"):
        return False
    if a.get("char_exact") is not True or b.get("char_exact") is not True:
        return False
    if a.get("section_path") != b.get("section_path"):
        return False
    if a.get("clause") != b.get("clause"):
        return False
    return True


def _overlap_for(
    prev_hit: RetrievalHit, prev_text: str, cur_hit: RetrievalHit, cur_text: str
) -> int:
    if not _same_window_family(prev_hit, cur_hit):
        return 0
    a = prev_hit.chunk.anchor
    b = cur_hit.chunk.anchor
    exact = 0
    prev_end = a.get("char_end")
    cur_start = b.get("char_start")
    if isinstance(prev_end, int) and isinstance(cur_start, int):
        candidate = prev_end - cur_start
        if 0 < candidate < len(cur_text) and candidate <= len(prev_text):
            # 只有文本确实以 prev 结尾开头时才裁剪，防止坐标漂移误伤。
            if cur_text.startswith(prev_text[-candidate:]):
                exact = candidate
    if exact >= _MIN_OVERLAP:
        return exact
    limit = min(len(prev_text), len(cur_text), _MAX_OVERLAP)
    for size in range(limit, _MIN_OVERLAP - 1, -1):
        if cur_text.startswith(prev_text[-size:]):
            return size
    return 0


def dedup_overlap(
    hits: Sequence[RetrievalHit], texts: Sequence[str] | None = None
) -> list[str]:
    """裁剪相邻窗口重复前缀；返回与 ``hits`` 等长的渲染文本。"""
    source = list(texts) if texts is not None else [
        hit.chunk.text for hit in hits
    ]
    if len(source) != len(hits):
        raise ValueError("texts 必须与 hits 一一对应")
    result: list[str] = []
    prev_hit: RetrievalHit | None = None
    prev_text = ""
    for hit, text in zip(hits, source):
        trimmed = text
        if prev_hit is not None:
            overlap = _overlap_for(prev_hit, prev_text, hit, text)
            if overlap:
                candidate = text[overlap:]
                # 剩余过短说明几乎整条重复，保留原文以免引用编号无内容。
                if len(candidate.strip()) >= _MIN_OVERLAP:
                    trimmed = candidate
        result.append(trimmed)
        prev_hit = hit
        prev_text = trimmed
    return result


def fit_context(
    hits: Sequence[RetrievalHit],
    *,
    max_chars: int | None = None,
    prefix_enabled: bool = True,
) -> FittedContext:
    """按排名装入候选并生成渲染文本；``max_chars=None`` 时只去重叠。"""
    overhead = _overhead(prefix_enabled)
    limit = None if max_chars is None else max(1, int(max_chars))
    selected: list[RetrievalHit] = []
    texts: list[str] = []
    used = 0
    clipped = 0
    prev_hit: RetrievalHit | None = None
    prev_text = ""

    for hit in hits:
        text = hit.chunk.text
        if prev_hit is not None:
            overlap = _overlap_for(prev_hit, prev_text, hit, text)
            if overlap and len(text[overlap:].strip()) >= _MIN_OVERLAP:
                text = text[overlap:]
        cost = len(text) + overhead
        if limit is not None:
            if selected and used + cost > limit:
                break
            if not selected and len(text) + overhead > limit:
                text = _clip_text(text, limit - overhead)
                clipped += 1
                cost = len(text) + overhead
        selected.append(hit)
        texts.append(text)
        used += cost
        prev_hit = hit
        prev_text = text

    return FittedContext(
        hits=selected,
        render_texts=texts,
        dropped=max(0, len(hits) - len(selected)),
        clipped=clipped,
        chars=used,
    )


def fit_hits(
    hits: Sequence[RetrievalHit],
    *,
    max_chars: int | None = None,
    prefix_enabled: bool = True,
) -> list[RetrievalHit]:
    """仅返回预算内的 hits（供 QAPipeline 在 generate 前调用）。"""
    return fit_context(
        hits, max_chars=max_chars, prefix_enabled=prefix_enabled
    ).hits
