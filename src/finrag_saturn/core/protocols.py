"""Protocol 接口契约总表（FRS-RA-003 5.1）。

全部接口以 types.py 数据类型为参数/返回值；adapters/ 与 core/ 提供实现。
runtime_checkable 供测试与装配校验（仅校验成员存在性）。
"""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, BinaryIO, ClassVar, Protocol, runtime_checkable

from finrag_saturn.types import (
    AccessFilter,
    Answer,
    AuditEvent,
    AuthSession,
    ChatMessage,
    Chunk,
    ChunkPolicy,
    Document,
    IndexStats,
    ParseStatus,
    PermissionGrant,
    RetrievalHit,
    Session,
    StoredFile,
    User,
)


@runtime_checkable
class Loader(Protocol):
    """单格式文档加载（F-01）。formats 机制为多引擎替换预留（R-01）。"""

    formats: ClassVar[frozenset[str]]

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        """加载文档并抽取元数据；不支持时抛 UnsupportedFormatError。"""
        ...


@runtime_checkable
class Chunker(Protocol):
    """切片（F-02）：按 ChunkPolicy 切片，表格整体不切。"""

    def chunk(self, doc: Document, *, policy: ChunkPolicy | None = None) -> list[Chunk]:
        ...


@runtime_checkable
class Indexer(Protocol):
    """索引生命周期（F-03）：增量 / 删除 / 全量重建。"""

    def upsert(self, chunks: Sequence[Chunk]) -> IndexStats:
        ...

    def delete_document(
        self, document_id: str, *, corpus_id: str | None = None
    ) -> None:
        ...

    def rebuild(self, corpus_id: str) -> IndexStats:
        ...


@runtime_checkable
class Retriever(Protocol):
    """检索（F-04）：混合召回 + 融合，AccessFilter 前置过滤。"""

    def retrieve(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[RetrievalHit]:
        ...


@runtime_checkable
class Reranker(Protocol):
    """精排（F-05）。"""

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit], *, top_k: int
    ) -> list[RetrievalHit]:
        ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """向量化 Provider（NF-08 可替换）。"""

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        ...

    def embed_query(self, text: str) -> list[float]:
        ...


@runtime_checkable
class ChatProvider(Protocol):
    """对话生成 Provider（NF-01 支持流式）。

    stream=False 返回完整文本 str；stream=True 返回增量文本迭代器。
    """

    def chat(
        self, messages: Sequence[ChatMessage], *, stream: bool = False
    ) -> str | Iterator[str]:
        ...


@runtime_checkable
class RerankProvider(Protocol):
    """外部精排服务 Provider。"""

    def rerank(
        self, query: str, documents: Sequence[str], *, top_k: int
    ) -> list[float]:
        ...


@runtime_checkable
class Generator(Protocol):
    """受控生成（F-06/F-08）：强制引用对齐 + 拒答判定。"""

    def generate(
        self,
        question: str,
        hits: Sequence[RetrievalHit],
        history: Sequence[ChatMessage] | None = None,
    ) -> Answer:
        ...


@runtime_checkable
class StorageProvider(Protocol):
    """文件存储抽象（local / minio）：不提供 get，仅以 materialize 桥接 Parser。

    materialize 返回只读路径上下文：Local 零拷贝直接给出存储路径；MinIO 下载
    到 dest_dir 下的临时目录，退出 with 时清理。
    """

    backend: ClassVar[str]  # "local" | "minio"

    def put(self, key: str, data: BinaryIO, *, content_type: str = "") -> None:
        ...

    def open(self, key: str) -> BinaryIO:
        ...

    def materialize(
        self,
        key: str,
        dest_dir: str | Path,
        *,
        filename: str | None = None,
    ) -> AbstractContextManager[Path]:
        ...

    def delete(self, key: str) -> None:
        ...

    def exists(self, key: str) -> bool:
        ...

    def check_ready(self) -> None:
        ...


@runtime_checkable
class Authorizer(Protocol):
    """权限模型（F-10）。"""

    def access_filter(self, user: User) -> AccessFilter:
        ...

    def authorize(self, user: User, action: str, resource: str) -> None:
        """违规抛 PermissionDeniedError。"""
        ...


@runtime_checkable
class AuditLogger(Protocol):
    """审计写入与检索（F-11）。"""

    def log(self, event: AuditEvent) -> None:
        ...

    def query(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        ...


@runtime_checkable
class AuthStore(Protocol):
    """认证与账号安全字段持久化（等保三级：会话、口令历史、锁定状态）。

    T2a 细化：并入用户登记/检索（UserAdminService 与组合根引导依赖）。
    """

    def save_user(self, user: User) -> None:
        ...

    def get_user_by_id(self, user_id: str) -> User | None:
        ...

    def get_user_by_username(self, username: str) -> User | None:
        ...

    def list_users(self) -> list[User]:
        ...

    def get_user_security(self, user_id: str) -> dict[str, Any] | None:
        """返回 password_hash/password_changed_at/must_change_password/
        failed_attempts/locked_until/last_login_at；用户不存在返回 None。"""
        ...

    def set_password(
        self,
        user_id: str,
        password_hash: str,
        *,
        must_change_password: bool = False,
        changed_at: str | None = None,
    ) -> None:
        ...

    def update_user_security(self, user_id: str, **fields: object) -> None:
        ...

    def record_login_failure(
        self, user_id: str, *, max_failures: int, lock_minutes: int
    ) -> dict[str, Any]:
        ...

    def reset_login_failure(
        self, user_id: str, *, last_login_at: str | None = None
    ) -> None:
        ...

    def add_password_history(
        self, user_id: str, password_hash: str, *, changed_at: str | None = None
    ) -> None:
        ...

    def list_password_history(self, user_id: str, *, limit: int = 5) -> list[str]:
        ...

    def save_auth_session(self, session: AuthSession) -> None:
        ...

    def get_auth_session(self, token_hash: str) -> AuthSession | None:
        ...

    def touch_auth_session(self, token_hash: str, *, last_seen_at: str | None = None) -> None:
        ...

    def delete_auth_session(self, token_hash: str) -> None:
        ...

    def prune_user_auth_sessions(self, user_id: str, *, keep: int = 3) -> int:
        ...

    def prune_auth_sessions(self, *, idle_minutes: int = 30, now: str | None = None) -> int:
        ...

    # ---- TOTP 双因素（T3）：仅在 FINRAG_TOTP_ENABLE=true 时被调用 ----

    def get_user_totp(self, user_id: str) -> dict[str, Any] | None:
        """返回 totp_secret/totp_enabled/totp_confirmed_at/totp_last_step；
        用户不存在返回 None。"""
        ...

    def set_user_totp_secret(self, user_id: str, secret: str) -> None:
        """enroll/重新 enroll：写新密钥并复位 enabled/confirmed/last_step。"""
        ...

    def confirm_user_totp(self, user_id: str, *, confirmed_at: str, last_step: int) -> bool:
        """验证成功即启用；同一步仅可确认一次（防并发重放），返回是否生效。"""
        ...

    def disable_user_totp(self, user_id: str) -> None:
        """清空密钥并置 enabled=false。"""
        ...

    def advance_totp_last_step(self, user_id: str, step: int) -> bool:
        """重放锚点单调推进（仅 step 严格大于锚点才更新），返回是否推进。"""
        ...

    def verify_audit_chain(self) -> bool:
        ...


@runtime_checkable
class SessionStore(Protocol):
    """会话持久化（F-07）。"""

    def create(self, user_id: str, *, title: str = "") -> str:
        ...

    def get_session(self, session_id: str) -> Session | None:
        ...

    def list_sessions(self, user_id: str) -> list[Session]:
        ...

    def delete(self, session_id: str) -> None:
        ...

    def append_message(self, session_id: str, message: ChatMessage) -> None:
        ...

    def history(self, session_id: str) -> list[ChatMessage]:
        ...


# ---- T2a 存储角色拆分（R3 §5.3）------------------------------------------
# 方法签名与既有 SqliteStore 行为逐一对齐；SqliteStore / PgStore 双实现均满足。
# 服务层类型标注可改用角色协议（按需渐进，不做大规模重构）。


@runtime_checkable
class DocumentStore(Protocol):
    """文档元数据与接入状态机持久化（F-09）。"""

    def save_document(self, doc: Document) -> None:
        """UPSERT：仅供首次登记等有意插入场景。"""
        ...

    def update_document_if_exists(self, doc: Document) -> bool:
        """行已存在才更新；不存在返回 False，绝不插入（防已删文档复活）。"""
        ...

    def get_document(self, document_id: str) -> Document | None:
        ...

    def find_document_by_source(self, corpus_id: str, source_uri: str) -> Document | None:
        ...

    def list_documents(self, *, corpus_id: str | None = None) -> list[Document]:
        ...

    def delete_document(self, document_id: str) -> None:
        ...

    def delete_document_if_terminal(self, document_id: str) -> bool:
        """仅 indexed/failed 可删；单语句完成状态判断 + 删除。"""
        ...

    def update_parse_status(
        self,
        document_id: str,
        status: str | ParseStatus,
        *,
        error: str | None = None,
        error_type: str | None = None,
    ) -> None:
        ...

    def count_documents(self, corpus_id: str | None = None) -> int:
        """登记文档行数（含解析失败登记；持久层行计数口径）。"""
        ...

    def count_indexed_documents(self, corpus_id: str | None = None) -> int:
        """索引口径文档数：仅统计已产生切片（已入索引）的文档。

        /index/stats 与 rebuild 响应统一采用此口径，避免接入失败登记行
        让同一语料的 doc_count 在两个管理端点间漂移（e2e IDX-04）。
        """
        ...


@runtime_checkable
class FileStore(Protocol):
    """文件存储记录（文件身份 = 内容 SHA-256，F-09）。"""

    def save_file(self, record: StoredFile) -> bool:
        """按 (sha256, backend) 去重；返回是否真正新建记录。"""
        ...

    def get_file(self, file_id: str) -> StoredFile | None:
        ...

    def get_file_by_sha(self, sha256: str, backend: str) -> StoredFile | None:
        ...

    def delete_file(self, file_id: str) -> None:
        ...

    def count_documents_by_file(self, file_id: str) -> int:
        ...


@runtime_checkable
class ChunkStore(Protocol):
    """切片与索引状态持久化（F-03）。

    T2b 专用的 ``replace_document_chunks`` / ``get_chunks_by_ids``（含
    doc version 快照）为 PgStore 扩展面，不纳入本协议：SQLite 默认路径
    不引入写时版本语义。
    """

    def save_chunks(
        self,
        chunks: Sequence[Chunk],
        *,
        corpus_id: str,
        data_level: str,
    ) -> None:
        ...

    def load_chunks(self) -> list[tuple[Chunk, str, str]]:
        ...

    def delete_chunks(self, document_id: str) -> list[str]:
        ...

    def count_chunks(self, corpus_id: str | None = None) -> int:
        ...

    def save_index_stats(self, stats: IndexStats) -> None:
        ...

    def index_stats(self, corpus_id: str) -> IndexStats | None:
        ...

    def list_index_stats(self) -> list[IndexStats]:
        ...


@runtime_checkable
class GrantStore(Protocol):
    """授权矩阵条目持久化（F-10）。"""

    def add_grant(self, grant: PermissionGrant) -> None:
        ...

    def save_grant(self, grant: PermissionGrant) -> bool:
        """幂等保存：等价条目已存在时不重复插入。"""
        ...

    def list_grants(self) -> list[PermissionGrant]:
        ...


@runtime_checkable
class AuditChainStore(AuditLogger, Protocol):
    """审计哈希链持久化（F-11）：写入、校验、留存清理。"""

    def verify_audit_chain(self) -> bool:
        ...

    def audit_chain_status(self) -> tuple[bool, str]:
        ...

    def prune_audit(self, retention_days: int) -> int:
        ...


@runtime_checkable
class PersistentStore(
    DocumentStore,
    FileStore,
    ChunkStore,
    GrantStore,
    AuditChainStore,
    AuthStore,
    SessionStore,
    Protocol,
):
    """T2a 组合根装配用聚合协议：覆盖全部持久化角色。

    SqliteStore（默认）与 PgStore 均满足；运行时行为不因类型标注改变。
    """
