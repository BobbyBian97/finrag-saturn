"""RerankProvider 实现：外部精排端点（F-05，可关）。M2 实现。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.protocols import RerankProvider


class OpenAICompatRerankProvider(RerankProvider):
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def rerank(
        self, query: str, documents: Sequence[str], *, top_k: int
    ) -> list[float]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
