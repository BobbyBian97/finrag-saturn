"""ChatProvider 实现：OpenAI 兼容 /chat/completions。M2 实现。"""
from __future__ import annotations

from collections.abc import Iterator, Sequence

from finrag_saturn.core.protocols import ChatProvider
from finrag_saturn.types import ChatMessage


class OpenAICompatChatProvider(ChatProvider):
    """支持流式（NF-01）与重试。"""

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
        self.max_retries = max_retries

    def chat(
        self, messages: Sequence[ChatMessage], *, stream: bool = False
    ) -> object | Iterator[str]:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
