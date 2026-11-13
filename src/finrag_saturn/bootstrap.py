"""组合根（Composition Root）：Settings → 适配器 → 核心域 → 用例服务。

唯一同时依赖 adapters/services/core 的装配点；API 层经 deps.get_container 复用。
"""
from __future__ import annotations

from dataclasses import dataclass

from finrag_saturn.adapters.openai_compat.chat import OpenAICompatChatProvider
from finrag_saturn.adapters.openai_compat.embedding import OpenAICompatEmbeddingProvider
from finrag_saturn.adapters.openai_compat.rerank import OpenAICompatRerankProvider
from finrag_saturn.adapters.parsers.csv import CsvLoader
from finrag_saturn.adapters.parsers.docx import DocxLoader
from finrag_saturn.adapters.parsers.excel import ExcelLoader
from finrag_saturn.adapters.parsers.html import HtmlLoader
from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.pdf import PdfLoader
from finrag_saturn.adapters.parsers.text import TextLoader
from finrag_saturn.adapters.stores.hybrid_index import (
    Bm25Retriever,
    HybridIndex,
    VectorRetriever,
)
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.generation.answer import GroundedGenerator
from finrag_saturn.core.generation.refusal import RefusalPolicy
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.core.protocols import ChatProvider, EmbeddingProvider
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.observability import monitor
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.services.qa_service import QAService
from finrag_saturn.services.session_service import SessionService
from finrag_saturn.types import ChunkPolicy, User


@dataclass
class Container:
    """装配结果：API/UI 经此取用全部单例。"""

    settings: Settings
    store: SqliteStore
    index: HybridIndex
    authorizer: RoleBasedAuthorizer
    ingest: IngestService
    corpus: CorpusService
    sessions: SessionService
    qa: QAService


def _build_loaders() -> LoaderRegistry:
    registry = LoaderRegistry()
    for loader in (
        PdfLoader(),
        DocxLoader(),
        HtmlLoader(),
        ExcelLoader(),
        CsvLoader(),
        TextLoader(),
        OfdLoader(),  # 显式不支持：路由到专门的报错 Loader（F-01）
    ):
        registry.register(loader)
    return registry


def _seed_dev_admin(store: SqliteStore) -> None:
    """开发环境空库引导：预置 admin 账号（TQ-6 前的本地身份占位）。"""
    if not store.list_users():
        store.save_user(User(id="admin", username="admin", role="admin"))


def build_container(
    settings: Settings | None = None,
    *,
    chat: ChatProvider | None = None,
    embedder: EmbeddingProvider | None = None,
) -> Container:
    """构建完整依赖图；chat/embedder 可注入（测试或本地替身）。"""
    settings = settings or Settings.from_env()
    monitor.configure(settings)  # 链路监控总开关在此生效（关闭时零埋点开销）
    store = SqliteStore(settings.db_path)

    if embedder is None and settings.embedding_enable:
        embedder = OpenAICompatEmbeddingProvider(
            base_url=settings.embedding_base_url or settings.base_url,
            api_key=settings.embedding_api_key or settings.api_key,
            model=settings.embedding_model,
            batch_size=settings.embedding_batch_size,
            timeout=settings.timeout,
            max_retries=settings.max_retries,
        )
    chat_provider = chat or OpenAICompatChatProvider(
        base_url=settings.base_url,
        api_key=settings.api_key,
        model=settings.chat_model,
        timeout=settings.timeout,
        max_retries=settings.max_retries,
    )

    index = HybridIndex(store=store, embedder=embedder)
    chunker = FixedWindowChunker(
        ChunkPolicy(size=settings.chunk_size, overlap=settings.chunk_overlap)
    )
    authorizer = RoleBasedAuthorizer(store.list_grants(), audit_logger=store)

    rerank_provider = None
    if settings.rerank_enable and settings.rerank_model:
        rerank_provider = OpenAICompatRerankProvider(
            base_url=settings.base_url,
            api_key=settings.api_key,
            model=settings.rerank_model,
            timeout=settings.timeout,
            max_retries=settings.max_retries,
        )

    retriever = HybridRetriever(
        bm25=Bm25Retriever(index),
        vector=VectorRetriever(index, embedder) if embedder is not None else None,
        rrf_k=settings.rrf_k,
        candidate_k=settings.candidate_k,
    )
    generator = GroundedGenerator(
        chat=chat_provider,
        refusal=RefusalPolicy(settings.refusal_min_score),
        disclaimer=settings.disclaimer_text,
    )
    pipeline = QAPipeline(
        authorizer=authorizer,
        retriever=retriever,
        generator=generator,
        reranker=RerankStage(rerank_provider),
        audit_logger=store,
        session_store=store,
        top_k=settings.top_k,
        candidate_k=settings.candidate_k,
        max_history_messages=settings.max_history_messages,
    )

    container = Container(
        settings=settings,
        store=store,
        index=index,
        authorizer=authorizer,
        ingest=IngestService(
            loaders=_build_loaders(),
            chunker=chunker,
            indexer=index,
            store=store,
            policy=chunker.policy,
            audit_logger=store,
        ),
        corpus=CorpusService(store=store, indexer=index, audit_logger=store),
        sessions=SessionService(store),
        qa=QAService(pipeline),
    )

    if settings.env == "dev":
        _seed_dev_admin(store)
    store.prune_audit(settings.audit_retention_days)
    return container
