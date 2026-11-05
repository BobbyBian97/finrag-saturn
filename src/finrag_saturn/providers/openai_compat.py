"""OpenAI-compatible chat and embedding providers."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Any

import httpx

from ..errors import ProviderError
from .base import ChatMessage


class _OpenAICompatibleBase:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        timeout: float,
        max_retries: int,
        client: httpx.Client | None = None,
    ) -> None:
        if not base_url.strip():
            raise ProviderError("base_url 不能为空")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.max_retries = max(0, max_retries)
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _post(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        url = f"{self.base_url}{path}"
        last_error: ProviderError | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.post(url, json=payload, headers=self._headers())
            except httpx.HTTPError as exc:
                last_error = ProviderError(f"请求模型服务失败：{exc.__class__.__name__}")
                if attempt < self.max_retries:
                    time.sleep(min(0.2 * (2**attempt), 2.0))
                    continue
                raise last_error from exc

            if response.status_code == 429 or response.status_code >= 500:
                body = response.text[:500]
                last_error = ProviderError(
                    f"模型服务返回 {response.status_code}：{body}"
                )
                if attempt < self.max_retries:
                    time.sleep(min(0.2 * (2**attempt), 2.0))
                    continue
                raise last_error

            if response.status_code >= 400:
                body = response.text[:500]
                raise ProviderError(f"模型服务返回 {response.status_code}：{body}")
            return response

        raise last_error or ProviderError("模型服务请求失败")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class OpenAICompatibleChat(_OpenAICompatibleBase):
    """Chat provider for ``/chat/completions`` endpoints."""

    name = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 3,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            client=client,
        )
        if not model.strip():
            raise ProviderError("chat_model 不能为空")
        self.model = model.strip()

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in messages
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        response = self._post("/chat/completions", payload)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("模型服务返回了非 JSON 响应") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("模型服务响应缺少 choices[0].message.content") from exc

        if not isinstance(content, str) or not content.strip():
            raise ProviderError("模型服务返回空回答")
        return content.strip()


class OpenAICompatibleEmbedding(_OpenAICompatibleBase):
    """Embedding provider for ``/embeddings`` endpoints."""

    name = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 3,
        batch_size: int = 32,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            client=client,
        )
        if not model.strip():
            raise ProviderError("embedding_model 不能为空")
        self.model = model.strip()
        self.batch_size = max(1, batch_size)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []

        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            response = self._post(
                "/embeddings", {"model": self.model, "input": batch}
            )
            try:
                data = response.json()
            except ValueError as exc:
                raise ProviderError("Embedding 服务返回了非 JSON 响应") from exc

            items = data.get("data") if isinstance(data, dict) else None
            if not isinstance(items, list) or len(items) != len(batch):
                raise ProviderError("Embedding 服务返回的数据条数与输入不一致")

            if all(isinstance(item, dict) and "index" in item for item in items):
                items = sorted(items, key=lambda item: int(item["index"]))

            for item in items:
                embedding = item.get("embedding") if isinstance(item, dict) else None
                if not isinstance(embedding, list) or not embedding:
                    raise ProviderError("Embedding 服务返回了空向量")
                if not all(
                    isinstance(value, (int, float)) and math.isfinite(value)
                    for value in embedding
                ):
                    raise ProviderError("Embedding 向量包含非法数值")
                vectors.append([float(value) for value in embedding])

        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise ProviderError("Embedding 服务返回的向量维度不一致")
        return vectors
