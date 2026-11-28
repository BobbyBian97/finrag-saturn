"""T2b 分布式索引共用契约：引擎写入载荷与权限过滤规约（零外部依赖）。

QdrantIndex / MeiliIndex / DistributedIndex 共享。引擎客户端依赖只在具体
适配器 ``__init__`` 内延迟导入：缺依赖时 fail-closed 抛 ProviderError，
local 后端与模块导入（test_imports 全量扫描）不受影响。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from finrag_saturn.types import AccessFilter


@dataclass
class IndexPoint:
    """单个切片的引擎写入载荷；两引擎共用，各取所需字段。

    - Qdrant 取 vector + 元数据 payload（含 section_path/clause/is_table/seq）；
    - Meili 取 index_text + 过滤字段（corpus_id/data_level/doc_version/doc_id/seq）；
    - doc_version 为写入时文档版本的**尽力而为**副本（供引擎侧过滤展示），
      权威值始终是 PG chunks 行上的快照（查询侧补偿窗口以 PG 为准）。
    """

    chunk_id: str
    doc_id: str
    corpus_id: str
    data_level: str
    doc_version: int
    seq: int
    is_table: bool = False
    section_path: list[str] = field(default_factory=list)
    clause: str | None = None
    index_text: str = ""
    vector: list[float] = field(default_factory=list)


@dataclass(frozen=True)
class AccessSpec:
    """引擎过滤规约：``(corpus_id, data_level)`` 的 OR 列表。

    corpus_id 为 None 表示该级别不限制语料（旧口径的通配语料）。
    成对语义避免把多条 grant 展开成语料×分级笛卡尔积。
    """

    pairs: tuple[tuple[str | None, str], ...]


def access_filter_spec(access: AccessFilter) -> AccessSpec | None:
    """权限前置过滤规约（语义对齐 HybridIndex.allowed_chunk_ids）。

    返回 None = 默认拒绝。成对授权（``allowed_pairs``）优先；旧口径
    （仅 sets）按语料×分级展开，保持既有调用方兼容。
    """
    pairs: list[tuple[str | None, str]] = []
    if access.allowed_pairs:
        for corpus, level in access.allowed_pairs:
            pairs.append((None if corpus == "*" else corpus, level.value))
    elif access.allowed_corpuses and access.allowed_levels:
        corpuses: list[str | None] = (
            [None]
            if "*" in access.allowed_corpuses
            else sorted(access.allowed_corpuses)
        )
        pairs = [
            (corpus, level.value)
            for corpus in corpuses
            for level in sorted(access.allowed_levels, key=lambda item: item.value)
        ]
    if not pairs:
        return None
    unique = sorted(set(pairs), key=lambda item: (item[0] or "", item[1]))
    return AccessSpec(tuple(unique))
