"""Qdrant 向量引擎适配器（T2b）：Cosine 检索 + payload 权限前置过滤。

- 集合名可配置（默认 ``finrag_chunks``）；distance=Cosine；首次 upsert 按实际
  向量维度建集合，已有集合维度不符时抛清晰 ProviderError（不静默重建）。
- payload 必含：chunk_id（原始 id）、doc_id、corpus_id、data_level、doc_version、
  section_path（list，可空）、clause（可空）、is_table、seq；为 corpus_id /
  data_level / doc_version / doc_id 建 keyword/integer payload 索引支撑过滤与
  按文档删除。
- 点 id 陷阱：本项目 chunk id 并非 UUID，而是 ``{doc_id}-{seq:04d}``
  （``core.ingest.chunkers`` 产物，doc_id 为 uuid4().hex，如
  ``2bcc…-0000``）；Qdrant 点 id 需 UUID → ``_point_id`` 先直解（兼容历史
  纯 hex / 带连字符形态），复合 id 走 uuid5 固定命名空间确定性派生——写入
  与删除必须共享同一映射，否则删除漏删；原始 id 存 payload（``chunk_id``）。
- 权限过滤在引擎侧前置（corpus_id/data_level payload 过滤），score 即余弦
  相似度（distance=Cosine，有界 [-1, 1]）。

依赖 ``qdrant-client`` 延迟导入；连接不可达 fail-closed 抛 ProviderError，
绝不静默回退本地实现。演示环境（Podman/WSL 卷）实测：集合创建 ~9-13s、
payload 索引各 ~9-21s（fsync 主导），点级操作均 <1.5s——集合生命周期必须
走 ``admin_timeout``（client 构造级超时），检索热路径可另行收紧。
"""
from __future__ import annotations

import threading
import uuid
from collections.abc import Sequence

from finrag_saturn.adapters.stores.index_common import IndexPoint, access_filter_spec
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.types import AccessFilter

# 单次 upsert 请求的点数上限：演示环境单请求 <1s；大批量 rebuild 分批提交，
# 避免单请求负载过大触发网络/网关超时。
_UPSERT_BATCH = 256

# payload 索引定义：(字段, schema)：keyword 支撑过滤/按文档删除，integer 支撑
# doc_version 数值过滤。
_PAYLOAD_INDEXES: tuple[tuple[str, str], ...] = (
    ("corpus_id", "keyword"),
    ("data_level", "keyword"),
    ("doc_version", "integer"),
    ("doc_id", "keyword"),
)

# uuid5 派生命名空间（固定值，一经选定绝不更换）：点 id 必须跨进程/跨重启
# 稳定——upsert 与 delete_points_by_ids 必须由同一 chunk id 派生同一点 id，
# 映射漂移即删除漏删、引擎残留（drift）。若更换此常量须同步执行引擎全量重建。
_POINT_NAMESPACE = uuid.UUID("7f3c2a58-1e94-4b6d-9c0f-8a2b5d4e6f10")


def _point_id(chunk_id: str) -> str:
    """chunk id → Qdrant 点 id（UUID 字符串，确定性派生）。

    真实 chunk id 为 ``{doc_id}-{seq:04d}``（chunkers.py 产物，doc_id 为
    uuid4().hex），本身不是合法 UUID：先按 UUID 直解（兼容历史纯 hex /
    带连字符形态，行为与旧版一致），解析失败则用固定命名空间 uuid5 确定性
    派生——同一 chunk id 永远映射到同一点 id，写入与删除共享该映射；原始
    chunk id 存 payload（``chunk_id``），DistributedIndex 检索回源不依赖点 id。

    空 / None / 非字符串直接报错：静默跳过会造成「PG 有、引擎无」的隐性
    drift，宁可 fail-closed。
    """
    if not isinstance(chunk_id, str) or not chunk_id:
        raise ProviderError(
            f"chunk id 不得为空或非字符串：{chunk_id!r}；"
            "分布式索引的点 id 派生依赖非空 chunk id"
        )
    try:
        return str(uuid.UUID(chunk_id))
    except ValueError:
        return str(uuid.uuid5(_POINT_NAMESPACE, chunk_id))


class QdrantIndex:
    """Qdrant 集合的门面：建集/写点/删点/余弦检索，供 DistributedIndex 组合。"""

    def __init__(
        self,
        *,
        url: str,
        collection: str = "finrag_chunks",
        timeout: float = 10.0,
        admin_timeout: float = 60.0,
        api_key: str = "",
    ) -> None:
        if not collection:
            raise ProviderError("Qdrant 集合名不得为空（FINRAG_QDRANT_COLLECTION）")
        try:
            from qdrant_client import QdrantClient
        except ImportError as exc:
            raise ProviderError(
                "FINRAG_INDEX_BACKEND=distributed 需要 Qdrant 客户端；"
                '请安装 pip install -e ".[search]" 后重启'
            ) from exc
        self.collection = collection
        # 检索/点级操作热路径超时（query_points/count 支持逐请求覆盖）。
        self._timeout = max(int(timeout), 1)
        # 集合生命周期 + payload 索引 + 不支持逐请求超时的 upsert/delete：
        # 用构造级超时兜底（须容忍演示环境 ~20s 级的创建/索引耗时）。
        admin = max(float(admin_timeout), float(timeout))
        # 3b：Qdrant 开启鉴权后必须持 API Key（空 = 引擎未启用鉴权，兼容
        # 旧部署）；错钥/缺钥的请求被服务端 401 拒绝 → fail-closed 抛错。
        try:
            self._client = QdrantClient(
                url=url, timeout=int(admin), api_key=api_key or None
            )
        except Exception as exc:  # noqa: BLE001 - fail-closed：构造失败统一报错
            raise ProviderError(f"Qdrant 客户端初始化失败：{exc}") from exc
        try:
            self._client.get_collections()
        except Exception as exc:  # noqa: BLE001 - fail-closed：不可达绝不降级
            raise ProviderError(
                f"Qdrant 不可达（fail-closed）：{url} {exc}"
            ) from exc
        self._dim: int | None = None
        self._ensure_lock = threading.Lock()

    # ---- 内部工具 ----

    @staticmethod
    def _wrap(exc: Exception, what: str) -> ProviderError:
        return ProviderError(f"Qdrant {what} 失败：{exc}")

    @classmethod
    def _collection_missing(cls, exc: Exception) -> bool:
        """集合不存在（404）：等价于空引擎，删除/检索路径容忍为 no-op。"""
        return getattr(exc, "status_code", None) == 404

    def _collection_dim(self) -> int:
        """读取集合当前向量维度（named-vectors 与默认向量两种形态）。"""
        info = self._client.get_collection(self.collection)
        vectors = info.config.params.vectors
        if isinstance(vectors, dict):
            params = next(iter(vectors.values()))
        else:
            params = vectors
        size = getattr(params, "size", None)
        if not size:
            raise ProviderError(f"Qdrant 集合 {self.collection} 无向量配置，无法判定维度")
        return int(size)

    def _create_collection(self, dim: int) -> None:
        """建集合 + 四个 payload 索引（ensure/recreate 共用，调用方持锁）。"""
        from qdrant_client import models

        self._client.create_collection(
            collection_name=self.collection,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
            timeout=None,  # 使用构造级 admin 超时
        )
        for field, schema in _PAYLOAD_INDEXES:
            # create_payload_index 不支持逐请求超时 → 构造级超时兜底。
            self._client.create_payload_index(
                collection_name=self.collection,
                field_name=field,
                field_schema=getattr(models.PayloadSchemaType, schema.upper()),
            )
        self._dim = dim

    # ---- 集合生命周期 ----

    def ensure_collection(self, dim: int) -> None:
        """确保集合存在且维度一致；维度不符 fail-closed（不静默重建）。

        首次调用按实际向量维度建集合并创建 payload 索引；已存在时只校验维度。
        线程内串行（多文档并发 upsert 只建一次）。
        """
        with self._ensure_lock:
            if self._dim == dim:
                return
            try:
                if self._client.collection_exists(self.collection):
                    current = self._collection_dim()
                    if current != dim:
                        raise ProviderError(
                            f"Qdrant 集合 {self.collection} 向量维度为 {current}，"
                            f"与当前 embedding 维度 {dim} 不符；禁止混用 embedding 模型，"
                            "如需换维请执行索引全量重建（rebuild）"
                        )
                    self._dim = current
                    return
                self._create_collection(dim)
            except ProviderError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise self._wrap(exc, f"集合 {self.collection} 初始化") from exc

    def recreate(self, dim: int | None) -> None:
        """删除并按新维度重建集合（rebuild 专用，写锁内调用）。

        选择「删除重建」而非「清空点」：PG 是 chunks 唯一事实源，重建期间
        引擎短暂缺失可接受；删除重建可同时重置向量维度（换 embedding 模型）
        与 payload 索引，避免残留结构。``dim=None``（PG 无切片）只删不建，
        保持「引擎可空、不可脏」。
        """
        try:
            if self._client.collection_exists(self.collection):
                self._client.delete_collection(self.collection, timeout=None)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap(exc, f"删除集合 {self.collection}") from exc
        self._dim = None
        if dim is None:
            return
        try:
            self._create_collection(dim)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap(exc, f"重建集合 {self.collection}") from exc

    # ---- 点级写入/删除 ----

    def upsert_points(self, points: Sequence[IndexPoint]) -> None:
        if not points:
            return
        dim = len(points[0].vector)
        if dim == 0:
            raise ProviderError("Qdrant upsert 收到空向量：embedding 结果不得为空")
        self.ensure_collection(dim)
        from qdrant_client import models

        try:
            for start in range(0, len(points), _UPSERT_BATCH):
                batch = points[start : start + _UPSERT_BATCH]
                self._client.upsert(
                    collection_name=self.collection,
                    points=[
                        models.PointStruct(
                            id=_point_id(p.chunk_id),
                            vector=[float(x) for x in p.vector],
                            payload=self._payload(p),
                        )
                        for p in batch
                    ],
                    wait=True,
                )
        except Exception as exc:  # noqa: BLE001
            raise self._wrap(exc, "upsert") from exc

    @staticmethod
    def _payload(p: IndexPoint) -> dict[str, object]:
        return {
            "chunk_id": p.chunk_id,
            "doc_id": p.doc_id,
            "corpus_id": p.corpus_id,
            "data_level": p.data_level,
            "doc_version": int(p.doc_version),
            "section_path": list(p.section_path),
            "clause": p.clause,
            "is_table": bool(p.is_table),
            "seq": int(p.seq),
        }

    def delete_points_by_ids(self, chunk_ids: Sequence[str]) -> None:
        """按 chunk id 删点（PG 事实源已删的 id；引擎不存在则 no-op）。

        集合不存在（首次 upsert 前 / rebuild 空库删集合后）同样 no-op：PG 是
        唯一事实源，「引擎里不存在」即无该资源可删，不得让删除报错。
        """
        if not chunk_ids:
            return
        from qdrant_client import models

        try:
            self._client.delete(
                collection_name=self.collection,
                points_selector=models.PointIdsList(
                    points=[_point_id(cid) for cid in chunk_ids]
                ),
                wait=True,
            )
        except Exception as exc:  # noqa: BLE001
            if self._collection_missing(exc):
                # 与 search 的 404 容忍同风格；其它错误仍 fail-closed。
                return
            raise self._wrap(exc, "按 id 删点") from exc

    def delete_document(self, doc_id: str) -> None:
        """按 doc_id payload 过滤删点：兜底清除 PG 无记录的引擎残留（drift）。"""
        from qdrant_client import models

        try:
            self._client.delete(
                collection_name=self.collection,
                points_selector=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="doc_id", match=models.MatchValue(value=doc_id)
                        )
                    ]
                ),
                wait=True,
            )
        except Exception as exc:  # noqa: BLE001
            if self._collection_missing(exc):
                # 集合不存在：引擎无此文档的任何残留，no-op（见上）。
                return
            raise self._wrap(exc, f"按文档删点 {doc_id}") from exc

    # ---- 检索 ----

    def search(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int,
        access: AccessFilter,
    ) -> list[tuple[str, float]]:
        """余弦检索 + 权限前置过滤；返回 (原始 chunk_id, 余弦分) 按分数降序。

        默认拒绝（无有效授权）直接返回 []，不发起引擎请求；成对授权按
        ``(corpus, level)`` 构造 OR-of-AND 过滤，``"*"`` 仅省略语料子句。
        集合尚未建立（无任何切片）视为空索引，返回 [] 而非报错。
        """
        spec = access_filter_spec(access)
        if spec is None:
            return []
        from qdrant_client import models

        should: list[models.Filter] = []
        for corpus, level in spec.pairs:
            conditions: list[models.FieldCondition] = []
            if corpus is not None:
                conditions.append(
                    models.FieldCondition(
                        key="corpus_id", match=models.MatchValue(value=corpus)
                    )
                )
            conditions.append(
                models.FieldCondition(
                    key="data_level", match=models.MatchValue(value=level)
                )
            )
            should.append(models.Filter(must=conditions))
        try:
            response = self._client.query_points(
                collection_name=self.collection,
                query=[float(x) for x in query_vector],
                query_filter=models.Filter(should=should),
                limit=max(top_k, 1),
                with_payload=True,
                timeout=self._timeout,
            )
        except Exception as exc:  # noqa: BLE001
            if self._collection_missing(exc):
                # 集合尚未创建：等价于空索引（首次 upsert 前的检索）。
                return []
            raise self._wrap(exc, "向量检索") from exc
        hits: list[tuple[str, float]] = []
        for point in response.points:
            chunk_id = (point.payload or {}).get("chunk_id")
            if chunk_id:
                hits.append((str(chunk_id), float(point.score)))
        return hits
