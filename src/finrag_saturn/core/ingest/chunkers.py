"""切片（F-02）：可配置策略，表格整体性保持。"""
from __future__ import annotations

from finrag_saturn.core.protocols import Chunker
from finrag_saturn.types import Chunk, ChunkPolicy, Document

# 切片优先在句读边界截断（中文金融文本为主）
_BOUNDARY_CHARS = "。！？；\n.!?;"


def _split_text(text: str, policy: ChunkPolicy) -> list[str]:
    """固定窗口 + 重叠；窗口尾部 40% 内寻找句读边界优化截断点。"""
    size = max(policy.size, 1)
    overlap = max(min(policy.overlap, size - 1), 0)
    if len(text) <= size:
        return [text]

    pieces: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            boundary_from = start + int(size * 0.6)
            for i in range(end - 1, boundary_from - 1, -1):
                if text[i] in _BOUNDARY_CHARS:
                    end = i + 1
                    break
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return pieces


class FixedWindowChunker(Chunker):
    """固定窗口 + 重叠切片（一期默认）；表格块整块保留不切分。"""

    def __init__(self, policy: ChunkPolicy | None = None) -> None:
        self.policy = policy or ChunkPolicy()

    def chunk(self, doc: Document, *, policy: ChunkPolicy | None = None) -> list[Chunk]:
        p = policy or self.policy
        blocks = doc.meta.get("blocks") or []
        if not blocks:
            text = str(doc.meta.get("text") or "").strip()
            blocks = [{"text": text, "page": None, "section": None, "is_table": False}]

        chunks: list[Chunk] = []
        seq = 0
        for block in blocks:
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            is_table = bool(block.get("is_table"))
            pieces = [text] if (is_table and p.keep_table_whole) else _split_text(text, p)

            for piece in pieces:
                if (
                    len(piece) < p.min_chunk_chars
                    and chunks
                    and not is_table
                    and not chunks[-1].is_table
                    and chunks[-1].page == block.get("page")
                    and len(chunks[-1].text) + len(piece) <= p.size * 2
                ):
                    chunks[-1].text = f"{chunks[-1].text}\n{piece}"
                    continue
                chunks.append(
                    Chunk(
                        id=f"{doc.id}-{seq:04d}",
                        doc_id=doc.id,
                        seq=seq,
                        text=piece,
                        page=block.get("page"),
                        section=block.get("section"),
                        anchor={
                            "title": doc.title,
                            "source_uri": doc.source_uri,
                            "format": doc.format,
                        },
                        is_table=is_table,
                    )
                )
                seq += 1
        return chunks


class SemanticChunker:
    """语义切片（二期增强，结构感知）。"""

    def chunk(self, doc: Document, *, policy: ChunkPolicy | None = None) -> list[Chunk]:
        raise NotImplementedError("二期实现（FRS-RA-003 第 13 章）")
