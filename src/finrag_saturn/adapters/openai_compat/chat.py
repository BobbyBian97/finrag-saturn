"""ChatProvider 实现：OpenAI 兼容 /chat/completions（NF-01 流式 + 重试）。"""
from __future__ import annotations

import json
import time
from collections.abc import Iterator, Sequence

import httpx

from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.protocols import ChatProvider
from finrag_saturn.observability import monitor
from finrag_saturn.types import ChatMessage


class OpenAICompatChatProvider(ChatProvider):
    """支持流式（stream=True 返回增量迭代器）与指数退避重试。"""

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
        return f"{self.base_url.rstrip('/')}/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def chat(
        self, messages: Sequence[ChatMessage], *, stream: bool = False
    ) -> str | Iterator[str]:
        payload = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": stream,
        }
        if stream:
            return self._stream(payload)
        return self._complete(payload)

    def _complete(self, payload: dict) -> str:
        with monitor.span(
            "provider.chat",
            provider="openai_compat",
            model=self.model,
            stream=False,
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
                    data = response.json()
                    return str(data["choices"][0]["message"]["content"] or "")
                except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                    last_error = exc
                    if attempt + 1 < self.max_retries:
                        time.sleep(min(0.5 * (attempt + 1), 2.0))
            raise ProviderError(f"Chat 调用失败：{last_error}")

    def _stream(self, payload: dict) -> Iterator[str]:
        with monitor.span(
            "provider.chat",
            provider="openai_compat",
            model=self.model,
            stream=True,
        ):
            try:
                with httpx.stream(
                    "POST",
                    self._url(),
                    json=payload,
                    headers=self._headers(),
                    timeout=self.timeout,
                ) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if not line:
                            continue
                        data = (
                            line[5:].strip()
                            if line.startswith("data:")
                            else line.strip()
                        )
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        piece = (choices[0].get("delta") or {}).get("content")
                        if piece:
                            yield piece
            except httpx.HTTPError as exc:
                raise ProviderError(f"Chat 流式调用失败：{exc}") from exc
