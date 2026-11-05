"""Model provider exports and factories."""

from __future__ import annotations

from ..config import Settings
from .base import ChatMessage, ChatProvider, EmbeddingProvider
from .openai_compat import OpenAICompatibleChat, OpenAICompatibleEmbedding


def build_chat_provider(settings: Settings) -> ChatProvider:
    return OpenAICompatibleChat(
        base_url=settings.base_url,
        api_key=settings.api_key,
        model=settings.chat_model,
        timeout=settings.timeout,
        max_retries=settings.max_retries,
    )


def build_embedding_provider(settings: Settings) -> EmbeddingProvider | None:
    if not settings.enable_embeddings or not settings.embedding_model.strip():
        return None
    return OpenAICompatibleEmbedding(
        base_url=settings.embedding_base_url or settings.base_url,
        api_key=settings.embedding_api_key or settings.api_key,
        model=settings.embedding_model,
        timeout=settings.timeout,
        max_retries=settings.max_retries,
        batch_size=settings.embedding_batch_size,
    )


__all__ = [
    "ChatMessage",
    "ChatProvider",
    "EmbeddingProvider",
    "OpenAICompatibleChat",
    "OpenAICompatibleEmbedding",
    "build_chat_provider",
    "build_embedding_provider",
]
