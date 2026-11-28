"""引用构建（F-06）：由命中切片生成 Citation 列表，并与答案 [n] 标注对齐。"""
from __future__ import annotations

import re
from collections.abc import Sequence

from finrag_saturn.types import Chunk, Citation, RetrievalHit

_REF_RE = re.compile(r"\[(\d+)\]")
_SNIPPET_CHARS = 160
_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def _snippet(chunk: Chunk) -> str:
    """引用摘要：跳过表标题/表头/单位等重复脚手架，保留正文数值。"""
    scaffolding = {
        str(chunk.anchor.get(key)).strip()
        for key in ("table_title", "table_header", "table_unit")
        if chunk.anchor.get(key)
    }
    lines = [
        line
        for line in chunk.text.splitlines()
        if line.strip() and line.strip() not in scaffolding
    ]
    text = " ".join(" ".join(lines).split())
    if not text:
        text = " ".join(chunk.text.split())
    return _ZERO_WIDTH_RE.sub("", text)[:_SNIPPET_CHARS]


class CitationBuilder:
    """引用构建与编号对齐（F-06）：答案中的 [n] ↔ Citation 一一对应。"""

    def build(self, hits: Sequence[RetrievalHit]) -> list[Citation]:
        citations: list[Citation] = []
        for hit in hits:
            chunk = hit.chunk
            snippet = _snippet(chunk)
            citations.append(
                Citation(
                    doc_id=chunk.doc_id,
                    title=str(chunk.anchor.get("title") or chunk.doc_id),
                    page=chunk.page,
                    section=chunk.section,
                    snippet=snippet,
                    chunk_id=chunk.id,
                )
            )
        return citations

    def align(
        self, content: str, hits: Sequence[RetrievalHit]
    ) -> tuple[str, list[Citation]]:
        """按答案实际引用的 [n] 重排编号，保证引用列表与标注严格一致。

        - 无有效引用：返回全部来源（答案仍可溯源）；
        - 越界引用（如仅 3 条资料却标 [9]）剔除；
        - 引用按首次出现顺序重编号为 [1..m]。
        """
        full = self.build(hits)
        referenced = [int(m.group(1)) for m in _REF_RE.finditer(content)]
        valid = [n for n in referenced if 1 <= n <= len(hits)]
        if not valid:
            return content, full

        order: list[int] = []
        for n in valid:
            if n not in order:
                order.append(n)
        mapping = {old: new for new, old in enumerate(order, start=1)}

        def _replace(match: re.Match[str]) -> str:
            n = int(match.group(1))
            return f"[{mapping[n]}]" if n in mapping else ""

        aligned = _REF_RE.sub(_replace, content)
        return aligned, [full[n - 1] for n in order]
