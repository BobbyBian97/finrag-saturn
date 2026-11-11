"""语料管理用例（F-09）：文档全生命周期与解析质量报告。M1/M3 实现。"""
from __future__ import annotations

from typing import Any

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore


class CorpusService:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def list_documents(self, *, corpus_id: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def delete_document(self, document_id: str) -> None:
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")

    def quality_report(self, corpus_id: str) -> dict[str, Any]:
        """解析质量报告：失败原因分类统计。M3 实现。"""
        raise NotImplementedError("M3 治理补全实现（FRS-RA-003 第 13 章）")
