"""EmbeddingProvider 实现：OpenAI 兼容 /embeddings，批量分批。"""
from __future__ import annotations

import time
from collections.abc import Sequence

import httpx

from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.protocols import EmbeddingProvider
from finrag_saturn.observability import monitor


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
        num_gpu: int = 0,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.batch_size = max(1, batch_size)
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        # Ollama 专用：num_gpu=0 把 bge-m3 钉在 CPU，避免与 qwen 争 6GB 显存
        # 并被挤出后回载 GPU（R7 §4-1）。-1 = 不发送 options（非 Ollama 端点）。
        self.num_gpu = num_gpu

    def _url(self) -> str:
        return f"{self.base_url.rstrip('/')}/embeddings"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(self._embed(list(texts[start : start + self.batch_size])))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        payload: dict = {"model": self.model, "input": list(texts)}
        if self.num_gpu >= 0:
            payload["options"] = {"num_gpu": self.num_gpu}
        with monitor.span(
            "provider.embedding", provider="openai_compat", model=self.model, batch=len(texts)
        ) as span:
            last_error: Exception | None = None
            for attempt in range(self.max_retries):
                span.set_attribute("attempts", attempt + 1)
                try:
                    response = httpx.post(
                        self._url(),
                        json=payload,
                        headers=self._headers(),
                        timeout=self.timeout,
                    )
                    response.raise_for_status()
                    items = sorted(
                        response.json()["data"], key=lambda item: item.get("index", 0)
                    )
                    return [list(item["embedding"]) for item in items]
                except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                    last_error = exc
                    if attempt + 1 < self.max_retries:
                        time.sleep(min(0.5 * (attempt + 1), 2.0))
            raise ProviderError(f"Embedding 调用失败：{last_error}")
