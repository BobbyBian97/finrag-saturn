"""EmbeddingProvider 实现：OpenAI 兼容 /embeddings，批量分批。M2 实现。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.protocols import EmbeddingProvider


class OpenAICompatEmbeddingProvider(EmbeddingProvider):
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        batch_size: int = 32,
        timeout: float = 60.0,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.batch_size = batch_size
        self.timeout = timeout
        self.max_retries = max_retries

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")

    def embed_query(self, text: str) -> list[float]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
