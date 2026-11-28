"""核心数据类型：零框架依赖的实体与值对象（FRS-RA-003 第 6 章数据模型）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DataLevel(str, Enum):
    """数据分级（F-10/NF-06）：公开 / 内部 / 敏感。"""

    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"


class ParseStatus(str, Enum):
    """文档接入状态机（FRS-RA-003 5.3）。"""

    PENDING = "pending"
    PARSING = "parsing"
    INDEXING = "indexing"
    INDEXED = "indexed"
    FAILED = "failed"


@dataclass
class ChunkPolicy:
    """切片策略（F-02）：字符窗口 + token 预算 + 结构与前缀开关。"""

    size: int = 800
    overlap: int = 120
    keep_table_whole: bool = True
    min_chunk_chars: int = 50
    max_tokens: int = 1024
    table_max_tokens: int = 1500
    table_max_rows: int = 40
    token_safety: float = 0.85
    chars_per_token: float = 1.0
    structure_enable: bool = True
    context_prefix_enable: bool = True


@dataclass
class Document:
    """文档实体。effective/expiry 支撑法规时效判定（R-06）。"""

    id: str
    corpus_id: str
    title: str
    source_uri: str
    format: str
    data_level: DataLevel = DataLevel.INTERNAL
    parse_status: ParseStatus = ParseStatus.PENDING
    version: int = 1
    meta: dict[str, Any] = field(default_factory=dict)
    effective_date: str | None = None
    expiry_date: str | None = None
    created_by: str = ""
    created_at: str | None = None
    file_id: str | None = None
    sha256: str | None = None


@dataclass
class StoredFile:
    """文件存储记录（文件身份 = 内容 SHA-256，而非文件名）。"""

    id: str
    sha256: str
    storage_backend: str
    storage_key: str
    original_name: str
    content_type: str = ""
    size_bytes: int = 0
    created_by: str = ""
    created_at: str | None = None


@dataclass
class Chunk:
    """切片实体。anchor 保存原文定位信息（F-13 高亮）。"""

    id: str
    doc_id: str
    seq: int
    text: str
    page: int | None = None
    section: str | None = None
    anchor: dict[str, Any] = field(default_factory=dict)
    vector_ref: str | None = None
    is_table: bool = False


@dataclass
class IndexStats:
    """索引状态（F-03）。"""

    corpus_id: str
    doc_count: int = 0
    chunk_count: int = 0
    phase: str = "idle"
    updated_at: str | None = None


@dataclass
class RetrievalHit:
    """检索单元命中。route 标记来源：bm25 / vector / fusion / rerank。

    raw_score / raw_route 保存拒答阈值判定用的**原始检索分**（T0-2 方案 A）：
    - vector 路 = 余弦相似度（L2 归一化后有界 [-1, 1]）；
    - rerank 启用时 = rerank 分；
    - BM25 原始分无界，不参与阈值判定，raw_score 保持 None。
    RefusalPolicy 只认 raw_route in {"vector", "rerank"} 的 raw_score，
    绝不使用 RRF 融合分（上限 2/61≈0.033，量纲不可比）。
    """

    chunk: Chunk
    score: float
    route: str = "fusion"
    raw_score: float | None = None
    raw_route: str = ""


@dataclass
class Citation:
    """引用溯源（F-06）：与答案标注 [n] 一一对应。"""

    doc_id: str
    title: str
    page: int | None = None
    section: str | None = None
    snippet: str = ""
    # 原文预览定位：chunk_id 供 /documents/{id}/chunks/{chunk_id} 拉取全文。
    chunk_id: str = ""


@dataclass
class Answer:
    """生成结果：正常答案或拒答（F-08）。"""

    content: str
    citations: list[Citation] = field(default_factory=list)
    refused: bool = False
    refusal_reason: str | None = None
    evidence: list[RetrievalHit] = field(default_factory=list)
    latency_ms: float | None = None


@dataclass
class ChatMessage:
    """对话消息（F-07）；助手消息携带引用/拒答/耗时留痕。"""

    role: str
    content: str
    citations: list[Citation] = field(default_factory=list)
    refused: bool = False
    latency_ms: float | None = None


@dataclass
class User:
    """用户（一期本地表，TQ-6 确认后接 SSO）。"""

    id: str
    username: str
    dept: str = ""
    role: str = ""
    disabled: bool = False


@dataclass
class AuthSession:
    """登录会话（等保三级）：服务端仅保存令牌 SHA-256 哈希。"""

    token_hash: str
    user_id: str
    created_at: str
    expires_at: str
    last_seen_at: str
    scope: str = "full"


@dataclass
class AccessFilter:
    """权限可见范围（F-10）：检索前置过滤。

    语义：``allowed_pairs`` 非空时以其成对授权为准（``("*", level)`` 表示
    全部语料的该分级）；否则回退到 ``allowed_corpuses × allowed_levels``
    的旧口径（任一为空 = 默认拒绝）。成对语义用于避免把
    ``(研报, internal)`` 与 ``(交易, sensitive)`` 两条 grant 错放成
    ``(研报, sensitive)`` / ``(交易, internal)``。
    """

    allowed_corpuses: frozenset[str] = frozenset()
    allowed_levels: frozenset[DataLevel] = frozenset()
    allowed_pairs: frozenset[tuple[str, DataLevel]] = frozenset()

    def allows(self, corpus_id: str, level: DataLevel) -> bool:
        if self.allowed_pairs:
            return (corpus_id, level) in self.allowed_pairs or (
                "*",
                level,
            ) in self.allowed_pairs
        if not self.allowed_corpuses or not self.allowed_levels:
            return False
        return (
            "*" in self.allowed_corpuses or corpus_id in self.allowed_corpuses
        ) and level in self.allowed_levels

    @property
    def is_empty(self) -> bool:
        if self.allowed_pairs:
            return False
        return not self.allowed_corpuses or not self.allowed_levels


@dataclass(frozen=True)
class PermissionGrant:
    """授权矩阵条目（10.2）：角色/部门 × 语料 × 分级。"""

    subject: str
    corpus_id: str
    data_level: DataLevel = DataLevel.INTERNAL
    subject_type: str = "role"  # role | dept


@dataclass
class Session:
    """会话实体（F-07）。"""

    id: str
    user_id: str
    title: str = ""
    created_at: str | None = None


@dataclass
class AuditEvent:
    """审计事件（F-11）：事件清单见设计书 10.3。"""

    id: str
    ts: str
    user_id: str
    action: str
    resource: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    outcome: str = "ok"
