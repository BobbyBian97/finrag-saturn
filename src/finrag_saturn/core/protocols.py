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
    RetrievalHit,
    Session,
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
    """认证与账号安全字段持久化（等保三级：会话、口令历史、锁定状态）。"""

    def get_user_by_id(self, user_id: str) -> User | None:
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
