"""High-level facade for ingestion, retrieval, and question answering."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from pathlib import Path
from typing import Any

from .bm25 import BM25Index
from .chunking import chunk_loaded_document
from .config import DEFAULT_BASE_URL, Settings
from .errors import ConfigurationError, FinRAGError, IngestionError
from .loaders import load_bytes, supported_extensions
from .models import Answer, Chunk, Citation, Document, SearchHit
from .providers import (
    ChatProvider,
    EmbeddingProvider,
    build_chat_provider,
    build_embedding_provider,
)
from .providers.prompts import build_qa_messages
from .retrieval import dense_search, rrf_fuse
from .storage import Storage
from .tokenization import tokenize

logger = logging.getLogger(__name__)

_CITATION_RE = re.compile(r"[\[【]\s*(\d+)\s*[\]】]")


class FinRAGSaturn:
    """A local-first RAG knowledge base for finance documents."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        chat: ChatProvider | None = None,
        embedder: EmbeddingProvider | None = None,
        storage: Storage | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self._storage = storage or Storage(self.settings.db_path)
        self._chat = chat
        self._embedder = embedder
        self._created_chat = False
        self._created_embedder = False

        self._index_lock = threading.RLock()
        self._index_revision: int | None = None
        self._chunks: list[Chunk] = []
        self._chunks_by_id: dict[int, Chunk] = {}
        self._bm25_index: BM25Index | None = None

    # ------------------------------------------------------------------
    # Capability checks
    # ------------------------------------------------------------------
    @property
    def chat_configured(self) -> bool:
        if self._chat is not None:
            return True
        if not self.settings.chat_model.strip():
            return False
        custom_base = self.settings.base_url.rstrip("/") != DEFAULT_BASE_URL
        return bool(self.settings.api_key) or custom_base

    @property
    def embeddings_available(self) -> bool:
        if self._embedder is not None:
            return True
        if not self.settings.enable_embeddings or not self.settings.embedding_model.strip():
            return False
        base_url = (self.settings.embedding_base_url or self.settings.base_url).rstrip("/")
        has_key = bool(self.settings.embedding_api_key or self.settings.api_key)
        return has_key or base_url != DEFAULT_BASE_URL

    def _get_chat(self) -> ChatProvider:
        if self._chat is not None:
            return self._chat
        if not self.settings.chat_model.strip():
            raise ConfigurationError("未配置 chat_model，无法问答")
        if not self.chat_configured:
            raise ConfigurationError(
                "未配置 API Key；请设置 FINRAG_API_KEY 或在界面中填写，"
                "也可将 base_url 指向本地 OpenAI 兼容服务"
            )
        self._chat = build_chat_provider(self.settings)
        self._created_chat = True
        return self._chat

    def _get_embedder(self) -> EmbeddingProvider | None:
        if self._embedder is not None:
            return self._embedder
        if not self.embeddings_available:
            return None
        provider = build_embedding_provider(self.settings)
        if provider is not None:
            self._embedder = provider
            self._created_embedder = True
        return self._embedder

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------
    def add_file(self, path: str | Path, *, source_path: str | None = None) -> Document:
        file_path = Path(path)
        if not file_path.is_file():
            raise IngestionError(f"文件不存在：{file_path}")
        try:
            data = file_path.read_bytes()
        except OSError as exc:
            raise IngestionError(f"读取文件失败：{exc}") from exc
        return self.add_bytes(
            data,
            file_path.name,
            source_path=source_path or str(file_path.resolve()),
        )

    def add_bytes(
        self,
        data: bytes,
        filename: str,
        *,
        source_path: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Document:
        clean_name = Path(filename).name
        if not clean_name:
            raise IngestionError("filename 不能为空")
        if not data:
            raise IngestionError("文件为空")

        source = source_path or f"upload://{clean_name}"
        content_hash = hashlib.sha256(data).hexdigest()
        existing = self._storage.find_document_by_source(source)
        if existing is not None and existing.content_hash == content_hash:
            return existing

        loaded = load_bytes(data, clean_name)
        if not loaded.segments:
            raise IngestionError(f"未能从 {clean_name} 提取到文本")
        drafts = chunk_loaded_document(
            loaded,
            chunk_size=self.settings.chunk_size,
            chunk_overlap=self.settings.chunk_overlap,
        )
        if not drafts:
            raise IngestionError(f"未能从 {clean_name} 生成文本块")

        embeddings: list[list[float]] | None = None
        embedding_model: str | None = None
        try:
            embedder = self._get_embedder()
        except Exception as exc:
            raise IngestionError(f"向量模型配置失败：{exc}") from exc

        if embedder is not None:
            index_texts = [
                f"{draft.heading}\n{draft.text}" if draft.heading else draft.text
                for draft in drafts
            ]
            try:
                embeddings = embedder.embed(index_texts)
            except Exception as exc:
                raise IngestionError(f"生成向量失败，文档未写入：{exc}") from exc
            if len(embeddings) != len(drafts):
                raise IngestionError("Embedding 数量与文本块数量不一致")
            embedding_model = embedder.model

        merged_metadata = dict(loaded.metadata)
        merged_metadata.update(metadata or {})

        document, changed = self._storage.upsert_document(
            source_path=source,
            title=loaded.title or clean_name,
            file_type=loaded.file_type,
            content_hash=content_hash,
            size_bytes=len(data),
            metadata=merged_metadata,
            chunks=drafts,
            embeddings=embeddings,
            embedding_model=embedding_model,
        )
        if changed:
            self._invalidate_index()
        return document

    def add_directory(
        self,
        path: str | Path,
        *,
        recursive: bool = True,
        on_error: str = "raise",
    ) -> list[Document]:
        if on_error not in {"raise", "skip"}:
            raise ValueError("on_error 必须是 'raise' 或 'skip'")
        directory = Path(path)
        if not directory.is_dir():
            raise IngestionError(f"目录不存在：{directory}")

        supported = set(supported_extensions())
        candidates = directory.rglob("*") if recursive else directory.glob("*")
        documents: list[Document] = []
        for file_path in sorted(
            path for path in candidates if path.is_file() and path.suffix.lower() in supported
        ):
            try:
                documents.append(self.add_file(file_path))
            except FinRAGError as exc:
                if on_error == "skip":
                    logger.warning("跳过 %s：%s", file_path, exc)
                    continue
                raise
        return documents

    # ------------------------------------------------------------------
    # Retrieval and QA
    # ------------------------------------------------------------------
    def search(self, query: str, *, top_k: int | None = None) -> list[SearchHit]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query 不能为空")
        limit = self.settings.top_k if top_k is None else top_k
        if limit < 1:
            raise ValueError("top_k 必须大于 0")

        chunks, chunks_by_id, bm25_index = self._index_snapshot()
        if not chunks:
            return []

        candidate_limit = max(self.settings.candidate_k, limit)
        bm25_results = bm25_index.search(tokenize(query), candidate_limit)
        dense_results: list[tuple[int, float]] = []

        try:
            embedder = self._get_embedder()
        except Exception as exc:
            logger.warning("向量模型初始化失败，使用 BM25：%s", exc)
            embedder = None

        if embedder is not None:
            try:
                query_vectors = embedder.embed([query])
                if query_vectors:
                    dense_results = dense_search(
                        self._storage,
                        query_vectors[0],
                        model=embedder.model,
                        limit=candidate_limit,
                    )
            except Exception as exc:
                logger.warning("向量检索失败，降级为 BM25：%s", exc)

        if bm25_results and dense_results:
            fused = rrf_fuse(
                [bm25_results, dense_results],
                rrf_k=self.settings.rrf_k,
                limit=limit,
            )
        elif bm25_results:
            fused = bm25_results[:limit]
        elif dense_results:
            fused = dense_results[:limit]
        else:
            return []

        hits: list[SearchHit] = []
        for rank, (chunk_id, score) in enumerate(fused, start=1):
            chunk = chunks_by_id.get(chunk_id)
            if chunk is not None:
                hits.append(SearchHit.from_chunk(chunk, score=score, rank=rank))
        return hits

    def ask(
        self,
        question: str,
        *,
        top_k: int | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> Answer:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question 不能为空")
        if not 0 <= temperature <= 2:
            raise ValueError("temperature 必须在 0 到 2 之间")
        if max_tokens < 1:
            raise ValueError("max_tokens 必须大于 0")

        chat = self._get_chat()
        hits = self.search(question, top_k=top_k)
        model = getattr(chat, "model", None)
        if not hits:
            return Answer(
                text="资料中没有足够信息来回答这个问题。",
                citations=[],
                hits=[],
                model=model,
            )

        messages = build_qa_messages(
            question,
            hits,
            max_context_chars=self.settings.max_context_chars,
        )
        text = chat.complete(messages, temperature=temperature, max_tokens=max_tokens)
        return Answer(
            text=text,
            citations=self._parse_citations(text, hits),
            hits=hits,
            model=model,
        )

    def _parse_citations(self, text: str, hits: list[SearchHit]) -> list[Citation]:
        citations: list[Citation] = []
        seen: set[int] = set()
        for match in _CITATION_RE.finditer(text):
            number = int(match.group(1))
            if number < 1 or number > len(hits) or number in seen:
                continue
            seen.add(number)
            hit = hits[number - 1]
            citations.append(
                Citation(
                    number=number,
                    chunk_id=hit.chunk_id,
                    title=hit.title,
                    source_path=hit.source_path,
                    snippet=self._snippet(hit.text),
                    page=hit.page,
                    sheet=hit.sheet,
                    row_start=hit.row_start,
                )
            )
        return citations

    @staticmethod
    def _snippet(text: str, limit: int = 300) -> str:
        cleaned = " ".join(text.split())
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[:limit].rstrip() + "…"

    # ------------------------------------------------------------------
    # Knowledge base management
    # ------------------------------------------------------------------
    def list_documents(self) -> list[Document]:
        return self._storage.list_documents()

    def delete_document(self, document_id: int) -> bool:
        deleted = self._storage.delete_document(document_id)
        if deleted:
            self._invalidate_index()
        return deleted

    def stats(self) -> dict[str, Any]:
        result = self._storage.stats()
        result["chat_configured"] = self.chat_configured
        result["embeddings_available"] = self.embeddings_available
        return result

    # ------------------------------------------------------------------
    # Cache and lifecycle
    # ------------------------------------------------------------------
    def _invalidate_index(self) -> None:
        with self._index_lock:
            self._index_revision = None
            self._chunks = []
            self._chunks_by_id = {}
            self._bm25_index = None

    def _index_snapshot(self) -> tuple[list[Chunk], dict[int, Chunk], BM25Index]:
        revision = self._storage.get_chunk_revision()
        with self._index_lock:
            if self._index_revision != revision:
                chunks = self._storage.list_chunks()
                self._chunks = chunks
                self._chunks_by_id = {chunk.id: chunk for chunk in chunks}
                self._bm25_index = BM25Index(
                    (chunk.id, chunk.index_text) for chunk in chunks
                )
                self._index_revision = revision
            if self._bm25_index is None:
                self._bm25_index = BM25Index(())
            return self._chunks, self._chunks_by_id, self._bm25_index

    def close(self) -> None:
        if self._created_chat and self._chat is not None:
            self._chat.close()
        if self._created_embedder and self._embedder is not None:
            self._embedder.close()
        self._chat = None
        self._embedder = None
        self._created_chat = False
        self._created_embedder = False
        self._invalidate_index()

    def __enter__(self) -> FinRAGSaturn:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
