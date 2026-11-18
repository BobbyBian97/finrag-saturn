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


def access_filter_spec(
    access: AccessFilter,
) -> tuple[list[str], list[str]] | None:
    """权限前置过滤规约（语义对齐 HybridIndex.allowed_chunk_ids）。

    返回 None = 默认拒绝（allowed_corpuses / allowed_levels 任一为空）；
    否则返回 ``(语料集合, 级别值集合)``，语料集合为空列表表示通配
    （allowed_corpuses 含 "*"，不过滤语料）。引擎按此构造各自的过滤器。
    """
    if not access.allowed_corpuses or not access.allowed_levels:
        return None
    corpuses = (
        [] if "*" in access.allowed_corpuses else sorted(access.allowed_corpuses)
    )
    levels = sorted(level.value for level in access.allowed_levels)
    return corpuses, levels
