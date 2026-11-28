"""Meilisearch BM25 引擎适配器（T2b）：index_text 全文检索 + filter 权限前置。

- index uid 可配置（默认 ``finrag_chunks``）；primary key = ``chunk_id``；
  documents 只含 {chunk_id, index_text, corpus_id, data_level, doc_version,
  doc_id, seq}；``searchableAttributes`` 仅 index_text，
  ``filterableAttributes`` = corpus_id/data_level/doc_version/doc_id。
- 权限过滤在引擎侧前置（filter 表达式）；BM25 原始分无界不参与拒答阈值，
  命中分数使用 Meili 的 _rankingScore（RRF 只用排名，量纲无关）。
- api key 只从 Settings 读（repr=False）传入客户端，绝不打印；连接不可达
  或鉴权失败 fail-closed 抛 ProviderError，绝不静默回退本地实现。

依赖 ``meilisearch`` 延迟导入；所有写操作等待 Meili 异步任务完成并校验
任务状态（失败即报错），避免「接口成功、任务失败」的静默丢写。
"""
from __future__ import annotations

import json
import time
from collections.abc import Sequence

from finrag_saturn.adapters.stores.index_common import (
    AccessSpec,
    IndexPoint,
    access_filter_spec,
)
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.types import AccessFilter

# 单批 add_documents 的文档数上限（rebuild 全量写入分批）。
_DOC_BATCH = 256

# 任务状态轮询间隔：0.5s 对批级等待开销可忽略，又显著轻于原 SDK 的 50ms
# 空转（重索引负载下要等待数十分钟）。
_WAIT_POLL_S = 0.5


def meili_filter_strings(corpuses: Sequence[str], levels: Sequence[str]) -> list[str]:
    """旧口径权限规约 → Meili filter 表达式（数组 = AND，供单测/兼容）。

    语料通配（corpuses 为空）时省略语料子句；级别子句恒在。
    """
    out: list[str] = []
    if corpuses:
        out.append("corpus_id IN " + json.dumps(list(corpuses)))
    out.append("data_level IN " + json.dumps(list(levels)))
    return out


def meili_filter_for_spec(spec: AccessSpec) -> list[list[str]]:
    """成对权限规约 → Meili filter（顶层数组 = AND，内层数组 = OR）。

    Meili 语义：``["a","b"]`` 是 AND，``[["a","b"]]`` 是 OR。因此所有
    grant 必须放进**同一个**内层数组，每个 grant 用 ``AND`` 连接语料与
    分级；否则会退化成「(语料=a OR 级别=x) AND (语料=b OR 级别=y)」，
    既可能越权召回，也会让通配 sysadmin 的多个级别互斥为空。
    """
    clauses: list[str] = []
    for corpus, level in spec.pairs:
        parts = ["data_level IN " + json.dumps([level])]
        if corpus is not None:
            parts.insert(0, "corpus_id IN " + json.dumps([corpus]))
        clauses.append(" AND ".join(parts))
    return [clauses]


class MeiliIndex:
    """Meilisearch index 的门面：建索引/写文档/删除/检索，供 DistributedIndex 组合。"""

    def __init__(
        self,
        *,
        url: str,
        api_key: str = "",
        index_uid: str = "finrag_chunks",
        timeout: float = 30.0,
        search_timeout: float = 10.0,
    ) -> None:
        if not index_uid:
            raise ProviderError("Meilisearch index uid 不得为空（FINRAG_MEILI_INDEX）")
        try:
            import meilisearch
        except ImportError as exc:
            raise ProviderError(
                "FINRAG_INDEX_BACKEND=distributed 需要 Meilisearch 客户端；"
                '请安装 pip install -e ".[search]" 后重启'
            ) from exc
        self._uid = index_uid
        self._timeout = max(int(timeout), 1)
        self._search_timeout = max(int(search_timeout), 1)
        try:
            # api_key 空串传 None：无鉴权头（Meili 未设 master key 的场景）。
            # 写/任务等待用长超时（大批量索引可达 230–370s）；检索用独立的
            # 短超时，避免 Meili 繁忙时把 API 线程池按分钟级阻塞。
            self._client = meilisearch.Client(url, api_key or None, timeout=self._timeout)
            self._search_client = meilisearch.Client(
                url, api_key or None, timeout=self._search_timeout
            )
        except Exception as exc:  # noqa: BLE001 - fail-closed：构造失败统一报错
            raise ProviderError(f"Meilisearch 客户端初始化失败：{exc}") from exc
        try:
            # /health 无需鉴权，不能证明 key 正确；用 /version（需鉴权）做连通
            # 与授权双重校验：401/连接失败都 fail-closed（错误信息不含 key）。
            self._client.version()
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"Meilisearch 不可达或鉴权失败（fail-closed）：{url} {exc}"
            ) from exc

    # ---- 内部工具 ----

    def _index(self):
        return self._client.get_index(self._uid)

    def _search_index(self):
        return self._search_client.get_index(self._uid)

    def _wait(self, task, what: str) -> None:
        """等待 Meili 异步任务完成并校验状态（failed 即报错）。

        不用 SDK ``wait_for_task``：它在轮询 ``GET /tasks/{uid}`` 遇到瞬时
        408 时直接抛出。2026-11-19 大中文文档实测：重索引负载下 Meili
        （v1.15，actix 层）会对状态查询返回空体 408，而服务端任务本身仍在
        推进并最终 succeeded——SDK 把轮询噪声当任务失败，触发假失败与清理
        竞态孤儿（Meili 20k+ vs PG 16k）。这里自行轮询：408 视为「暂时查
        不到」继续等待，其余错误仍 fail-closed，超过整体 deadline 报超时。
        """
        uid = getattr(task, "task_uid", None)
        deadline = time.monotonic() + self._timeout
        while True:
            try:
                result = self._client.get_task(uid)
            except Exception as exc:  # noqa: BLE001
                if not self._is_retryable_wait_error(exc):
                    raise ProviderError(
                        f"Meilisearch 任务等待失败（{what}）：{exc}"
                    ) from exc
            else:
                status = getattr(result, "status", None)
                if status is None and isinstance(result, dict):
                    status = result.get("status")
                if status not in ("enqueued", "processing"):
                    if status != "succeeded":
                        raise ProviderError(
                            f"Meilisearch 任务失败（{what}）：status={status}"
                        )
                    return
            if time.monotonic() >= deadline:
                raise ProviderError(
                    f"Meilisearch 任务等待超时（{what}）：task={uid} "
                    f"超过 {self._timeout}s 仍未完成"
                )
            time.sleep(_WAIT_POLL_S)

    @staticmethod
    def _is_retryable_wait_error(exc: Exception) -> bool:
        """轮询期可重试错误：仅服务端 408（状态查询瞬时超时）。"""
        return getattr(exc, "status_code", None) == 408

    @staticmethod
    def _is_index_not_found(exc: Exception) -> bool:
        text = str(getattr(exc, "code", "") or "") + " " + str(exc)
        return "index_not_found" in text

    # ---- 索引生命周期 ----

    def ensure_index(self) -> None:
        """幂等确保 index 存在并带正确 settings（不覆盖已有 settings 之外的行为）。"""
        try:
            index = self._index()
        except Exception as exc:  # noqa: BLE001
            if not self._is_index_not_found(exc):
                raise ProviderError(f"Meilisearch 索引读取失败：{exc}") from exc
            task = self._client.create_index(self._uid, {"primaryKey": "chunk_id"})
            self._wait(task, "create_index")
            index = self._index()
        try:
            task = index.update_settings(
                {
                    "searchableAttributes": ["index_text"],
                    "filterableAttributes": [
                        "corpus_id",
                        "data_level",
                        "doc_version",
                        "doc_id",
                    ],
                }
            )
            self._wait(task, "update_settings")
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Meilisearch settings 更新失败：{exc}") from exc

    def clear(self) -> None:
        """清空全部文档（rebuild 用；index 不存在视为已空）。"""
        try:
            index = self._index()
        except Exception as exc:  # noqa: BLE001
            if self._is_index_not_found(exc):
                return
            raise ProviderError(f"Meilisearch 索引读取失败：{exc}") from exc
        try:
            task = index.delete_all_documents()
            self._wait(task, "delete_all_documents")
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Meilisearch 清空失败：{exc}") from exc

    def delete_index(self) -> None:
        """删除整个 index（生命周期管理；调用方应确保 index 已存在）。

        与 QdrantIndex.recreate 的「只删不建」半程对齐，供集成测试 teardown
        等管理场景清理独占资源；服务端对不存在的 index 会先接任务后异步失败，
        因此不做幂等容忍——存在性由调用方保证。
        """
        try:
            task = self._client.delete_index(self._uid)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Meilisearch 索引删除失败：{exc}") from exc
        self._wait(task, "delete_index")

    # ---- 文档写入/删除 ----

    @staticmethod
    def _document(p: IndexPoint) -> dict[str, object]:
        return {
            "chunk_id": p.chunk_id,
            "index_text": p.index_text,
            "corpus_id": p.corpus_id,
            "data_level": p.data_level,
            "doc_version": int(p.doc_version),
            "doc_id": p.doc_id,
            "seq": int(p.seq),
        }

    def upsert_documents(self, points: Sequence[IndexPoint]) -> None:
        if not points:
            return
        self.ensure_index()
        index = self._index()
        try:
            for start in range(0, len(points), _DOC_BATCH):
                task = index.add_documents(
                    [self._document(p) for p in points[start : start + _DOC_BATCH]]
                )
                self._wait(task, "add_documents")
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Meilisearch 文档写入失败：{exc}") from exc

    def delete_documents(self, chunk_ids: Sequence[str]) -> None:
        """按 chunk id 删文档（PG 事实源已删的 id；引擎无该 id 则 no-op）。

        index 不存在（首次 upsert 前 / 引擎全新未初始化）同样 no-op：与
        ``delete_document``/``search`` 的 ``index_not_found`` 容忍同风格。
        SDK 0.43 无未废弃的按 id 批删路由：``ids`` 形参（/documents/delete-batch）
        虽标记 deprecated 但为唯一批删通道且对服务端 v1.15.0 实测有效；主键
        chunk_id 不在 filterableAttributes（按规格固定四字段），filter 路由
        无法表达按 id 删除。SDK 升级时需关注该形参的存废。
        """
        if not chunk_ids:
            return
        try:
            task = self._index().delete_documents(ids=list(chunk_ids))
            self._wait(task, "delete_documents")
        except Exception as exc:  # noqa: BLE001
            if self._is_index_not_found(exc):
                # 引擎里不存在即无资源可删（PG 是唯一事实源），不得报错；
                # 其它错误仍 fail-closed。
                return
            raise ProviderError(f"Meilisearch 按 id 删除失败：{exc}") from exc

    def delete_document(self, doc_id: str) -> None:
        """按 doc_id filter 删文档：兜底清除 PG 无记录的引擎残留（drift）。"""
        try:
            task = self._index().delete_documents(filter=f'doc_id = "{doc_id}"')
            self._wait(task, "delete_document_by_filter")
        except Exception as exc:  # noqa: BLE001
            if self._is_index_not_found(exc):
                return
            raise ProviderError(f"Meilisearch 按文档删除失败（{doc_id}）：{exc}") from exc

    # ---- 检索 ----

    def search(
        self, query: str, *, top_k: int, access: AccessFilter
    ) -> list[tuple[str, float]]:
        """BM25 全文检索 + 权限前置过滤；返回 (chunk_id, 排名分) 按相关度降序。

        默认拒绝（任一权限集合为空）直接返回 []，不发起引擎请求。分数取
        Meili 的 ``_rankingScore``（[0, 1]，量纲与本地 BM25 无关但 RRF 融合
        只依赖排名，语义等价）；不可用时回退 0.0 保持排序信息不丢失。
        """
        spec = access_filter_spec(access)
        if spec is None:
            return []
        try:
            result = self._search_index().search(
                query,
                {
                    "limit": max(top_k, 1),
                    "filter": meili_filter_for_spec(spec),
                    "showRankingScore": True,
                },
            )
        except Exception as exc:  # noqa: BLE001
            if self._is_index_not_found(exc):
                return []
            raise ProviderError(f"Meilisearch 检索失败：{exc}") from exc
        hits: list[tuple[str, float]] = []
        for hit in result.get("hits", []):
            chunk_id = hit.get("chunk_id")
            if chunk_id:
                score = hit.get("_rankingScore")
                hits.append((str(chunk_id), float(score) if score is not None else 0.0))
        return hits
