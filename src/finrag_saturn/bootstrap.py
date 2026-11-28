"""组合根（Composition Root）：Settings → 适配器 → 核心域 → 用例服务。

唯一同时依赖 adapters/services/core 的装配点；API 层经 deps.get_container 复用。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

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
from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.adapters.storage.minio import MinioStorage
from finrag_saturn.adapters.stores.hybrid_index import (
    Bm25Retriever,
    HybridIndex,
    VectorRetriever,
)
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings, load_app_settings
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.generation.answer import GroundedGenerator
from finrag_saturn.core.generation.refusal import RefusalPolicy
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.core.pipeline import QAPipeline
from finrag_saturn.core.protocols import (
    ChatProvider,
    EmbeddingProvider,
    Indexer,
    PersistentStore,
    StorageProvider,
)
from finrag_saturn.core.retrieval.hybrid import HybridRetriever
from finrag_saturn.core.retrieval.rerank import RerankStage
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.core.security.password_policy import validate_password
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.observability import monitor
from finrag_saturn.services.auth_service import AuthService
from finrag_saturn.services.corpus_service import CorpusService
from finrag_saturn.services.eval_service import EvalService
from finrag_saturn.services.files_service import FilesService
from finrag_saturn.services.ingest_runner import IngestRunner, IngestRunnerProtocol
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.services.qa_service import QAService
from finrag_saturn.services.session_service import SessionService
from finrag_saturn.services.user_admin_service import UserAdminService
from finrag_saturn.types import ChunkPolicy, DataLevel, PermissionGrant, User

logger = logging.getLogger(__name__)


@dataclass
class Container:
    """装配结果：API/UI 经此取用全部单例。"""

    settings: Settings
    store: PersistentStore  # T2a：SqliteStore | PgStore 双实现
    # T2b：local = HybridIndex；distributed = DistributedIndex（均满足 Indexer）。
    index: Indexer
    storage: StorageProvider
    authorizer: RoleBasedAuthorizer
    ingest: IngestService
    # T2c：local = IngestRunner（进程内）；arq = ArqIngestRunner（Valkey 队列）。
    ingest_runner: IngestRunnerProtocol
    files: FilesService
    corpus: CorpusService
    sessions: SessionService
    qa: QAService
    eval: EvalService
    auth: AuthService
    users: UserAdminService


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


def _seed_dev_admin(store: PersistentStore) -> None:
    """开发环境空库引导：预置 admin 账号（角色 sysadmin）。"""
    if not store.list_users():
        store.save_user(User(id="admin", username="admin", role="sysadmin"))


def _seed_anonymous_grant(store: PersistentStore) -> None:
    """生产环境匿名只读授权（T0-3）：匿名角色可见全语料 public 级。

    仅 prod 预置（幂等）；dev 不预置，避免改变既有 e2e 授权面——dev 下
    未登记用户保持默认拒绝。RoleBasedAuthorizer 的角色 grant 路径按
    subject_type="role" + subject=role 匹配，无需为 anonymous 特判。
    """
    store.save_grant(
        PermissionGrant(
            subject="anonymous",
            subject_type="role",
            corpus_id="*",
            data_level=DataLevel.PUBLIC,
        )
    )


def _ensure_admin_password(store: PersistentStore, settings: Settings) -> None:
    """FINRAG_ADMIN_PASSWORD 仅用于 admin 账号首次设密：已有哈希绝不覆盖。"""
    if not settings.admin_password:
        return
    user = store.get_user_by_username("admin")
    if user is None:
        return
    security = store.get_user_security(user.id) or {}
    if security.get("password_hash"):
        return
    errors = validate_password(settings.admin_password, user.username)
    if errors:
        logger.warning(
            "FINRAG_ADMIN_PASSWORD 不满足口令策略（%s），已忽略；"
            "admin 账号保持无口令、无法登录，请用 CLI set-password 设置强口令。",
            "；".join(errors),
        )
        return
    store.set_password(
        user.id, hash_password(settings.admin_password), must_change_password=True
    )


def _build_storage(settings: Settings) -> StorageProvider:
    """按配置装配存储后端；minio 缺少依赖/配置时构造即报错，绝不降级 local。"""
    if settings.storage_backend == "minio":
        return MinioStorage(
            endpoint=settings.storage_endpoint,
            bucket=settings.storage_bucket,
            access_key=settings.storage_access_key,
            secret_key=settings.storage_secret_key,
            region=settings.storage_region,
            prefix=settings.storage_prefix,
            use_path_style=settings.storage_use_path_style,
            verify_tls=settings.storage_verify_tls,
            auto_create_bucket=settings.storage_auto_create_bucket,
            timeout=settings.storage_timeout,
            max_retries=settings.storage_max_retries,
        )
    root = settings.storage_local_root or str(Path(settings.data_dir) / "files")
    return LocalStorage(root)


def _build_store(settings: Settings) -> PersistentStore:
    """T2a 存储后端装配：默认 sqlite；postgres 按 DSN 构造 PgStore。

    fail-closed：postgres 模式下依赖缺失或连接失败直接抛 ProviderError，
    绝不静默降级回 sqlite。schema 由 Alembic 管理（PgStore 初始化仅校验）。
    """
    if settings.store_backend == "postgres":
        try:
            from finrag_saturn.adapters.stores.pg_store import PgStore
        except ImportError as exc:
            raise ProviderError(
                "FINRAG_STORE_BACKEND=postgres 但缺少 PG 依赖；"
                '请安装 pip install -e ".[pg]" 后重启'
            ) from exc
        return PgStore(
            settings.pg_dsn,
            pool_min=settings.pg_pool_min,
            pool_max=settings.pg_pool_max,
        )
    return SqliteStore(settings.db_path)


def _build_index(
    settings: Settings,
    store: PersistentStore,
    embedder: EmbeddingProvider | None,
) -> Indexer:
    """T2b 索引后端装配：默认 local（HybridIndex）行为逐字节不变。

    distributed：Qdrant/Meili 依赖缺失、连接不可达、embedding 未配置均
    fail-closed 抛 ProviderError，绝不静默回退 local。装配校验（sqlite 事实源
    拒绝、embedding 开关）已在 Settings.__post_init__ 完成。
    """
    if settings.index_backend != "distributed":
        return HybridIndex(
            store=store,
            embedder=embedder,
            prefix_enabled=settings.chunk_context_prefix_enable,
        )
    if embedder is None:
        raise ProviderError(
            "FINRAG_INDEX_BACKEND=distributed 需要 embedding Provider"
            "（FINRAG_EMBEDDING_ENABLE=true）"
        )
    try:
        from finrag_saturn.adapters.stores.distributed_index import DistributedIndex
        from finrag_saturn.adapters.stores.meili_index import MeiliIndex
        from finrag_saturn.adapters.stores.qdrant_index import QdrantIndex
    except ImportError as exc:
        raise ProviderError(
            "FINRAG_INDEX_BACKEND=distributed 但缺少索引适配器依赖；"
            '请安装 pip install -e ".[search]" 后重启'
        ) from exc
    qdrant = QdrantIndex(
        url=settings.qdrant_url,
        collection=settings.qdrant_collection,
        timeout=settings.qdrant_timeout,
        admin_timeout=settings.qdrant_admin_timeout,
        # 3b：Qdrant API Key（空 = 引擎未启用鉴权；开启后缺钥即 fail-closed）。
        api_key=settings.qdrant_api_key,
    )
    meili = MeiliIndex(
        url=settings.meili_url,
        api_key=settings.meili_master_key,
        index_uid=settings.meili_index,
        timeout=settings.meili_timeout,
        search_timeout=settings.meili_search_timeout,
    )
    return DistributedIndex(
        store=store,
        embedder=embedder,
        qdrant=qdrant,
        meili=meili,
        prefix_enabled=settings.chunk_context_prefix_enable,
    )


def _build_embedder(settings: Settings) -> EmbeddingProvider | None:
    """embedding Provider 构造（仅对象创建，不发请求）；关闭时返回 None。"""
    if not settings.embedding_enable:
        return None
    return OpenAICompatEmbeddingProvider(
        base_url=settings.embedding_base_url or settings.base_url,
        api_key=settings.embedding_api_key or settings.api_key,
        model=settings.embedding_model,
        batch_size=settings.embedding_batch_size,
        timeout=settings.timeout,
        max_retries=settings.max_retries,
        num_gpu=settings.embedding_num_gpu,
    )


def _build_chunker(settings: Settings) -> FixedWindowChunker:
    """切片器装配：Settings → ChunkPolicy（build_container 与 worker 共用）。"""
    return FixedWindowChunker(
        ChunkPolicy(
            size=settings.chunk_size,
            overlap=settings.chunk_overlap,
            max_tokens=settings.chunk_max_tokens,
            table_max_tokens=settings.chunk_table_max_tokens,
            table_max_rows=settings.chunk_table_max_rows,
            token_safety=settings.chunk_token_safety,
            chars_per_token=settings.chunk_chars_per_token,
            structure_enable=settings.chunk_structure_enable,
            context_prefix_enable=settings.chunk_context_prefix_enable,
            keep_table_whole=settings.chunk_keep_table_whole,
        )
    )


def build_ingest_stack(settings: Settings) -> tuple[PersistentStore, IngestService]:
    """T2c worker 窄构建：store + storage + index + ingest（无 API 副作用）。

    与 build_container 共享 _build_store/_build_index/_build_loaders/_build_chunker
    装配逻辑，但不 seed dev admin / prod 匿名 grant、不 prune 会话与审计、不
    构建 chat/auth/qa——worker 进程只消费接入作业，绝不触碰 API 专用引导
    副作用（避免与 API 进程的 seed/prune 竞争）。distributed 索引下按
    Settings 构建 embedder（向量由 Qdrant 承担）。
    """
    store = _build_store(settings)
    storage = _build_storage(settings)
    index = _build_index(settings, store, _build_embedder(settings))
    chunker = _build_chunker(settings)
    temp_dir = settings.upload_temp_dir or str(Path(settings.data_dir) / "tmp")
    ingest = IngestService(
        loaders=_build_loaders(),
        chunker=chunker,
        indexer=index,
        store=store,
        policy=chunker.policy,
        audit_logger=store,
        storage=storage,
        temp_dir=temp_dir,
    )
    return store, ingest


def build_container(
    settings: Settings | None = None,
    *,
    chat: ChatProvider | None = None,
    embedder: EmbeddingProvider | None = None,
    storage: StorageProvider | None = None,
) -> Container:
    """构建完整依赖图；chat/embedder/storage 可注入（测试或本地替身）。"""
    settings = settings or load_app_settings()
    monitor.configure(settings)  # 链路监控总开关在此生效（关闭时零埋点开销）
    if settings.store_backend == "postgres" and settings.index_backend == "local":
        # PgStore.save_vectors 为 no-op、load_vectors 恒空：重启后向量检索与
        # 分数拒答会静默失效，属于不可接受的降级组合。
        raise ValueError(
            "FINRAG_STORE_BACKEND=postgres 必须配合 "
            "FINRAG_INDEX_BACKEND=distributed；local 索引会使向量在重启后丢失"
        )
    store = _build_store(settings)
    storage = storage or _build_storage(settings)
    temp_dir = settings.upload_temp_dir or str(Path(settings.data_dir) / "tmp")

    if embedder is None:
        embedder = _build_embedder(settings)
    chat_provider = chat or OpenAICompatChatProvider(
        base_url=settings.base_url,
        api_key=settings.api_key,
        model=settings.chat_model,
        timeout=settings.timeout,
        max_retries=settings.max_retries,
        stream_read_timeout=settings.stream_read_timeout,
    )

    index = _build_index(settings, store, embedder)
    chunker = _build_chunker(settings)
    if settings.env == "prod":
        # 匿名公开级 grant 必须先于 authorizer 快照落库（list_grants 只读一次）。
        _seed_anonymous_grant(store)
    authorizer = RoleBasedAuthorizer(store.list_grants(), audit_logger=store)

    rerank_provider = None
    if settings.rerank_enable and settings.rerank_model:
        rerank_provider = OpenAICompatRerankProvider(
            # T2c：rerank 独立端点（默认空 = 复用 base_url，行为不变）。
            base_url=settings.rerank_base_url or settings.base_url,
            api_key=settings.api_key,
            model=settings.rerank_model,
            timeout=settings.timeout,
            max_retries=settings.max_retries,
        )

    # T2b：检索器按索引后端装配；HybridRetriever 融合逻辑不动。
    if settings.index_backend == "distributed":
        from finrag_saturn.adapters.stores.distributed_index import (
            DistributedBm25Retriever,
            DistributedVectorRetriever,
        )

        bm25_retriever = DistributedBm25Retriever(index)
        vector_retriever = (
            DistributedVectorRetriever(index, embedder)
            if embedder is not None
            else None
        )
    else:
        bm25_retriever = Bm25Retriever(index)
        vector_retriever = (
            VectorRetriever(index, embedder) if embedder is not None else None
        )
    retriever = HybridRetriever(
        bm25=bm25_retriever,
        vector=vector_retriever,
        rrf_k=settings.rrf_k,
        candidate_k=settings.candidate_k,
    )
    if settings.env == "prod" and settings.refusal_min_score <= 0:
        # 阈值缺省 0.0 时 RefusalPolicy 的分数拒答整体跳过（fail-open），
        # prod 下必须显式标定；此告警用于发现 .env 未加载/漏配。
        logger.warning(
            "prod 下 FINRAG_REFUSAL_MIN_SCORE<=0：分数拒答不会触发，"
            "请确认 .env 已加载（FINRAG_ENV_FILE）且阈值已按评估标定"
        )
    generator = GroundedGenerator(
        chat=chat_provider,
        refusal=RefusalPolicy(settings.refusal_min_score),
        disclaimer=settings.disclaimer_text,
        prefix_enabled=settings.chunk_context_prefix_enable,
        max_context_chars=settings.max_context_chars,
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
        max_context_chars=settings.max_context_chars,
        context_prefix_enabled=settings.chunk_context_prefix_enable,
    )

    if settings.env == "dev":
        _seed_dev_admin(store)
    _ensure_admin_password(store, settings)

    auth = AuthService(store, settings=settings, audit_logger=store)
    files = FilesService(
        store=store,
        storage=storage,
        settings=settings,
        temp_dir=temp_dir,
        audit_logger=store,
    )
    ingest = IngestService(
        loaders=_build_loaders(),
        chunker=chunker,
        indexer=index,
        store=store,
        policy=chunker.policy,
        audit_logger=store,
        storage=storage,
        temp_dir=temp_dir,
    )
    # T2c 队列后端：默认 local（进程内单 worker，行为逐字节不变）；arq =
    # Valkey 持久队列 + 独立 worker 进程。构造不连接 Valkey；首次
    # enqueue/recover 投递时 fail-closed（不可达直接报错，不静默回退）。
    if settings.queue_backend == "arq":
        from finrag_saturn.services.arq_ingest_runner import ArqIngestRunner

        ingest_runner: IngestRunnerProtocol = ArqIngestRunner(
            ingest, settings=settings
        )
    else:
        ingest_runner = IngestRunner(ingest)
    qa_service = QAService(pipeline)
    container = Container(
        settings=settings,
        store=store,
        index=index,
        storage=storage,
        authorizer=authorizer,
        ingest=ingest,
        ingest_runner=ingest_runner,
        files=files,
        corpus=CorpusService(
            store=store, indexer=index, audit_logger=store, files=files
        ),
        sessions=SessionService(store),
        qa=qa_service,
        eval=EvalService(
            data_dir=settings.data_dir,
            qa=qa_service,
            retriever=retriever,
            authorizer=authorizer,
            top_k=settings.top_k,
        ),
        auth=auth,
        users=UserAdminService(store, auth=auth, audit_logger=store),
    )

    store.prune_auth_sessions(idle_minutes=settings.auth_idle_minutes)
    store.prune_audit(settings.audit_retention_days)
    return container
