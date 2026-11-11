"""接入用例（F-01~F-03）：加载→切片→索引的状态机编排。M1 实现。"""
from __future__ import annotations

from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.protocols import Indexer


class IngestService:
    def __init__(
        self,
        *,
        loaders: LoaderRegistry,
        chunker: FixedWindowChunker,
        indexer: Indexer,
    ) -> None:
        self.loaders = loaders
        self.chunker = chunker
        self.indexer = indexer

    def ingest(self, source: str, *, corpus_id: str, **kwargs) -> str:
        """接入单个文档，返回 document_id；状态经存储可查询。"""
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")
