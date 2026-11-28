"""OpenAI 兼容 embedding：批量/重试与 Ollama CPU 钉选选项。"""
from __future__ import annotations

import httpx

from finrag_saturn.adapters.openai_compat.embedding import (
    OpenAICompatEmbeddingProvider,
)


class _Response:
    def __init__(self, vectors: list[list[float]]) -> None:
        self._vectors = vectors

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return {
            "data": [
                {"index": index, "embedding": vector}
                for index, vector in enumerate(self._vectors)
            ]
        }


def test_embed_documents_sends_num_gpu_option(monkeypatch) -> None:
    captured: list[dict] = []

    def fake_post(url, **kwargs):
        captured.append(kwargs["json"])
        return _Response([[0.1, 0.2], [0.3, 0.4]])

    monkeypatch.setattr(httpx, "post", fake_post)
    provider = OpenAICompatEmbeddingProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
        model="bge-m3",
        num_gpu=0,
    )
    vectors = provider.embed_documents(["a", "b"])
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]
    assert captured[0]["options"] == {"num_gpu": 0}


def test_embed_documents_can_omit_num_gpu_option(monkeypatch) -> None:
    captured: list[dict] = []

    def fake_post(url, **kwargs):
        captured.append(kwargs["json"])
        return _Response([[0.1]])

    monkeypatch.setattr(httpx, "post", fake_post)
    provider = OpenAICompatEmbeddingProvider(
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        model="text-embedding-3-small",
        num_gpu=-1,
    )
    provider.embed_documents(["a"])
    assert "options" not in captured[0]
