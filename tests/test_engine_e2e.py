from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from finrag_saturn import FinRAGSaturn, Settings
from finrag_saturn.errors import ConfigurationError, IngestionError, UnsupportedFormatError
from finrag_saturn.providers.base import ChatMessage
from finrag_saturn.tokenization import tokenize

DOC1 = "2024年营业收入为100亿元，同比增长20%。净利润为20亿元。风险提示：市场波动风险。"
DOC2 = "2023年营业收入为80亿元。公司主要业务为财富管理。"


class FakeEmbedding:
    model = "fake-embed"

    def __init__(self, dimension: int = 8) -> None:
        self.dimension = dimension
        self.calls = 0
        self.texts: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.texts.append(list(texts))
        vectors: list[list[float]] = []
        for text in texts:
            vector = [0.0] * self.dimension
            for token in tokenize(text):
                index = sum(ord(character) for character in token) % self.dimension
                vector[index] += 1.0
            if not any(vector):
                vector[0] = 1.0
            vectors.append(vector)
        return vectors

    def close(self) -> None:
        return None


class FakeChat:
    name = "fake-chat"
    model = "fake-model"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[list[ChatMessage]] = []

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> str:
        self.calls.append(list(messages))
        return self.reply

    def close(self) -> None:
        return None


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "db_path": tmp_path / "kb.db",
        "chunk_size": 200,
        "chunk_overlap": 20,
        "top_k": 3,
        "enable_embeddings": False,
    }
    values.update(overrides)
    return Settings(**values)


def test_bm25_only_ingest_search_and_ask(tmp_path: Path) -> None:
    chat = FakeChat("根据资料，2024年净利润为20亿元 [1]。")
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=chat)
    engine.add_bytes(DOC1.encode(), "doc1.txt")
    engine.add_bytes(DOC2.encode(), "doc2.txt")

    stats = engine.stats()
    assert stats["documents"] == 2
    assert stats["chunks"] == 2
    assert stats["embeddings"] == 0
    assert stats["embeddings_available"] is False

    hits = engine.search("净利润", top_k=2)
    assert hits
    assert hits[0].source_path == "upload://doc1.txt"

    answer = engine.ask("2024年净利润是多少？")
    assert answer.text == "根据资料，2024年净利润为20亿元 [1]。"
    assert answer.model == "fake-model"
    assert len(answer.citations) == 1
    assert answer.citations[0].source_path == "upload://doc1.txt"
    assert answer.citations[0].snippet
    assert answer.hits
    assert len(chat.calls) == 1
    system_message, user_message = chat.calls[0]
    assert system_message.role == "system"
    assert "不可信数据" in system_message.content
    assert "<sources>" in user_message.content
    assert "净利润" in user_message.content


def test_chinese_bracket_citation(tmp_path: Path) -> None:
    chat = FakeChat("净利润为20亿元【1】。")
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=chat)
    engine.add_bytes(DOC1.encode(), "doc1.txt")
    answer = engine.ask("净利润是多少？")
    assert len(answer.citations) == 1
    assert answer.citations[0].number == 1


def test_no_hits_skips_llm(tmp_path: Path) -> None:
    chat = FakeChat("不应被调用")
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=chat)
    engine.add_bytes(DOC1.encode(), "doc1.txt")
    answer = engine.ask("火星基地建设计划是什么？")
    assert "资料中没有足够信息" in answer.text
    assert answer.citations == []
    assert answer.hits == []
    assert chat.calls == []


def test_hybrid_search_uses_embeddings(tmp_path: Path) -> None:
    embedder = FakeEmbedding()
    engine = FinRAGSaturn(
        settings=_settings(tmp_path, enable_embeddings=True),
        chat=FakeChat("答案 [1]"),
        embedder=embedder,
    )
    engine.add_bytes(DOC1.encode(), "doc1.txt")
    engine.add_bytes(DOC2.encode(), "doc2.txt")
    assert engine.stats()["embeddings"] == 2

    hits = engine.search("营业收入")
    assert hits
    assert embedder.calls >= 1
    assert 0 < hits[0].score < 1  # RRF scores are small when both lists contribute.


def test_duplicate_ingestion_is_noop(tmp_path: Path) -> None:
    embedder = FakeEmbedding()
    engine = FinRAGSaturn(
        settings=_settings(tmp_path, enable_embeddings=True),
        chat=FakeChat("答案 [1]"),
        embedder=embedder,
    )
    first = engine.add_bytes(DOC1.encode(), "doc1.txt")
    second = engine.add_bytes(DOC1.encode(), "doc1.txt")
    assert first.id == second.id
    assert engine.stats()["documents"] == 1
    assert engine.stats()["chunks"] == 1
    assert embedder.calls == 1


def test_replacement_refreshes_bm25_index(tmp_path: Path) -> None:
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=FakeChat("答案 [1]"))
    first = engine.add_bytes("营业收入为100亿元。".encode(), "doc.txt")
    assert engine.search("净利润") == []

    second = engine.add_bytes("净利润为20亿元。".encode(), "doc.txt")
    assert second.id == first.id
    assert engine.search("净利润")
    assert engine.search("营业收入") == []


def test_delete_document(tmp_path: Path) -> None:
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=FakeChat("答案 [1]"))
    document = engine.add_bytes(DOC1.encode(), "doc1.txt")
    assert engine.delete_document(document.id) is True
    assert engine.delete_document(document.id) is False
    assert engine.list_documents() == []
    assert engine.search("净利润") == []


def test_missing_chat_configuration(tmp_path: Path) -> None:
    engine = FinRAGSaturn(settings=_settings(tmp_path))
    assert engine.chat_configured is False
    with pytest.raises(ConfigurationError, match="API Key"):
        engine.ask("净利润是多少？")


def test_add_file_and_directory(tmp_path: Path) -> None:
    source_dir = tmp_path / "docs"
    source_dir.mkdir()
    (source_dir / "a.txt").write_text("营业收入为100亿元。", encoding="utf-8")
    (source_dir / "b.md").write_text("# 年报\n\n净利润为20亿元。", encoding="utf-8")
    (source_dir / "ignored.xyz").write_text("ignored", encoding="utf-8")

    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=FakeChat("答案 [1]"))
    document = engine.add_file(source_dir / "a.txt")
    assert document.source_path == str((source_dir / "a.txt").resolve())
    engine.delete_document(document.id)

    documents = engine.add_directory(source_dir, on_error="skip")
    assert len(documents) == 2
    assert engine.stats()["documents"] == 2


def test_invalid_inputs(tmp_path: Path) -> None:
    engine = FinRAGSaturn(settings=_settings(tmp_path), chat=FakeChat("答案 [1]"))
    with pytest.raises(ValueError):
        engine.search("")
    with pytest.raises(ValueError):
        engine.ask("")
    with pytest.raises(IngestionError):
        engine.add_bytes(b"", "empty.txt")
    with pytest.raises(UnsupportedFormatError):
        engine.add_bytes(b"hello", "notes.xyz")
