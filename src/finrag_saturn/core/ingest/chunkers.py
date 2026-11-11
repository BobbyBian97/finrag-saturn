"""切片（F-02）：可配置策略，表格整体性保持。"""
from __future__ import annotations

from finrag_saturn.core.protocols import Chunker
from finrag_saturn.types import Chunk, ChunkPolicy, Document


class FixedWindowChunker(Chunker):
    """固定窗口 + 重叠切片（一期默认）。M1 实现。"""

    def __init__(self, policy: ChunkPolicy | None = None) -> None:
        self.policy = policy or ChunkPolicy()

    def chunk(
        self, doc: Document, *, policy: ChunkPolicy | None = None
    ) -> list[Chunk]:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")


class SemanticChunker:
    """语义切片（二期增强，结构感知）。"""

    def chunk(
        self, doc: Document, *, policy: ChunkPolicy | None = None
    ) -> list[Chunk]:
        raise NotImplementedError("二期实现")
