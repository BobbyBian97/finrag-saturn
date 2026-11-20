"""RerankProvider 实现：外部精排端点（F-05，可关；兼容 Cohere/Jina 风格响应）。"""
from __future__ import annotations

import time
from collections.abc import Sequence

import httpx

from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.protocols import RerankProvider
from finrag_saturn.observability import monitor


class OpenAICompatRerankProvider(RerankProvider):
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max(1, max_retries)

    def _url(self) -> str:
        return f"{self.base_url.rstrip('/')}/rerank"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def rerank(
        self, query: str, documents: Sequence[str], *, top_k: int
    ) -> list[float]:
        """返回与 documents 等长、按原顺序对齐的相关性分数。"""
        if not documents:
            return []
        payload = {
            "model": self.model,
            "query": query,
            "documents": list(documents),
            "top_n": min(top_k, len(documents)),
        }
        with monitor.span(
            "provider.rerank",
            provider="openai_compat",
            model=self.model,
            documents=len(documents),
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
                    scores = [0.0] * len(documents)
                    for item in response.json().get("results", []):
                        index = int(item.get("index", -1))
                        if 0 <= index < len(scores):
                            score = item.get(
                                "relevance_score", item.get("score", 0.0)
                            )
                            scores[index] = float(score)
                    return scores
                except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                    last_error = exc
                    if attempt + 1 < self.max_retries:
                        time.sleep(min(0.5 * (attempt + 1), 2.0))
            raise ProviderError(f"Rerank 调用失败：{last_error}")
