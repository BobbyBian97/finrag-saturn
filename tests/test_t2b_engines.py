"""T2b 分布式索引测试：_point_id 纯单元 + 真实 Qdrant/Meilisearch/PG 集成。

两类用例：``_point_id`` 确定性派生单元测试（无外部服务，随主套件常跑）；
真实中间件集成用例逐个打 ``_gated``，需同时设置四个环境变量才运行：
  FINRAG_TEST_PG_DSN        演练库 DSN——本文件强制库名以 finrag_t2a 开头，
                            绝不写生产 finrag 库（与 T2a ETL 同一纪律）。
  FINRAG_TEST_QDRANT_URL    Qdrant 端点
  FINRAG_TEST_MEILI_URL     Meilisearch 端点
  FINRAG_TEST_MEILI_KEY     Meili master key——只经环境变量传递，绝不进入
                            命令行文本/断言/日志/提交。

资源隔离：collection/index 名固定前缀 ``t2b_test_``（附进程号+随机后缀），
teardown 只删除本文件创建的资源，绝不触碰 finrag_chunks 及任何既有资源。
演示环境（Podman/WSL）实测：Qdrant 集合创建 ~9-13s、payload 索引各
~9-21s（fsync 主导）→ 集合在会话内复用，每用例仅清点/清文档；rebuild
类用例按设计删除重建集合（耗时随之计入，属预期）。
"""
from __future__ import annotations

import math
import os
import random
import uuid
from collections.abc import Iterator
from urllib.parse import urlparse

import pytest

pytest.importorskip("qdrant_client")
pytest.importorskip("meilisearch")
pytest.importorskip("psycopg_pool")
pytest.importorskip("alembic")

from finrag_saturn.adapters.stores.distributed_index import (  # noqa: E402
    DistributedIndex,
)
from finrag_saturn.adapters.stores.index_common import IndexPoint  # noqa: E402
from finrag_saturn.adapters.stores.meili_index import MeiliIndex  # noqa: E402
from finrag_saturn.adapters.stores.pg_store import PgStore  # noqa: E402
from finrag_saturn.adapters.stores.qdrant_index import (  # noqa: E402
    QdrantIndex,
    _point_id,
)
from finrag_saturn.core.exceptions import ProviderError  # noqa: E402
from finrag_saturn.types import (  # noqa: E402
    AccessFilter,
    Chunk,
    DataLevel,
    Document,
    ParseStatus,
)

PG_DSN = os.environ.get("FINRAG_TEST_PG_DSN", "").strip()
QDRANT_URL = os.environ.get("FINRAG_TEST_QDRANT_URL", "").strip()
MEILI_URL = os.environ.get("FINRAG_TEST_MEILI_URL", "").strip()
MEILI_KEY = os.environ.get("FINRAG_TEST_MEILI_KEY", "").strip()

# 本文件混合两类用例：_point_id 纯单元（无外部服务，随主套件常跑）与
# 真实中间件集成（下方逐用例打 _gated，环境不齐默认跳过）。
_gated = pytest.mark.skipif(
    not (PG_DSN and QDRANT_URL and MEILI_URL and MEILI_KEY),
    reason="T2b 引擎集成测试需要 FINRAG_TEST_{PG_DSN,QDRANT_URL,MEILI_URL,MEILI_KEY}（默认跳过）",
)

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SUFFIX = f"{os.getpid()}_{random.randint(0, 0xFFFF):04x}"
_COLLECTION = f"t2b_test_q_{_SUFFIX}"
_INDEX_UID = f"t2b_test_m_{_SUFFIX}"
_DIM = 8


class _HashEmbedder:
    """确定性嵌入器：字符频率归一化向量（共享词的查询/切片互相命中）。"""

    def __init__(self, dim: int = _DIM) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for ch in text:
            vec[ord(ch) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _access(
    corpuses: set[str] | None = None, levels: set[DataLevel] | None = None
) -> AccessFilter:
    return AccessFilter(
        allowed_corpuses=frozenset({"research"} if corpuses is None else corpuses),
        allowed_levels=frozenset({DataLevel.INTERNAL} if levels is None else levels),
    )


def _doc(
    doc_id: str, *, corpus_id: str = "research", level: DataLevel = DataLevel.INTERNAL
) -> Document:
    return Document(
        id=doc_id,
        corpus_id=corpus_id,
        title=f"文档{doc_id}",
        source_uri=f"s/{doc_id}.pdf",
        format="pdf",
        data_level=level,
        parse_status=ParseStatus.INDEXED,
    )


def _chunks(doc_id: str, texts: list[str]) -> list[Chunk]:
    # chunk id 必须是真实产物形态 ``{uuid4().hex}-{seq:04d}``（chunkers.py
    # 生成规则）：Qdrant 点 id 派生路径（uuid5）的生产事故回归锚点。
    doc_hex = uuid.uuid4().hex
    return [
        Chunk(id=f"{doc_hex}-{i:04d}", doc_id=doc_id, seq=i, text=t)
        for i, t in enumerate(texts)
    ]


# ---- 单元：_point_id 确定性派生（无外部服务，随主套件常跑） ----


def test_point_id_real_chunk_id_is_valid_uuid() -> None:
    # 生产事故样本：复合 chunk id（{doc_id}-{seq:04d}）曾是 upsert 报错根因
    pid = _point_id("2bcc7548f1dc4c529e278d29d62b2a64-0000")
    assert str(uuid.UUID(pid)) == pid  # 派生结果本身是合法 UUID 字符串


def test_point_id_deterministic_and_distinct() -> None:
    cid = "2bcc7548f1dc4c529e278d29d62b2a64-0000"
    assert _point_id(cid) == _point_id(cid)  # 同输入同输出（删除依赖该映射）
    assert _point_id("2bcc7548f1dc4c529e278d29d62b2a64-0001") != _point_id(cid)
    assert _point_id("2bcc7548f1dc4c529e278d29d62b2a64") != _point_id(cid)


def test_point_id_hex_uuid_still_direct_parse() -> None:
    # 历史形态兼容：纯 32 位 hex / 带连字符 UUID 仍直解（与旧版行为一致）
    hex_id = uuid.uuid4().hex
    assert _point_id(hex_id) == str(uuid.UUID(hex_id))
    dashed = str(uuid.uuid4())
    assert _point_id(dashed) == dashed


def test_point_id_empty_fails_closed() -> None:
    with pytest.raises(ProviderError, match="chunk id"):
        _point_id("")
    with pytest.raises(ProviderError, match="chunk id"):
        _point_id(None)  # type: ignore[arg-type]


# ---- 单元：Meili 任务等待的 408 容忍（无外部服务，随主套件常跑） ----


class _FakeTaskRef:
    def __init__(self, uid: int = 1) -> None:
        self.task_uid = uid


class _FakeApiError(Exception):
    """模拟 meilisearch.errors.MeilisearchApiError（鸭子类型：status_code）。"""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"{status_code} Client Error: Request Timeout")
        self.status_code = status_code


class _FakeGetTaskClient:
    """按脚本出队响应：Exception 实例则抛出，字符串则是任务 status。"""

    def __init__(self, responses: list) -> None:
        self._responses = list(responses)
        self.calls = 0

    def get_task(self, uid: int):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"status": item}


class _FakeClock:
    """替换适配器模块的 time：sleep 只推进虚拟时钟，测试毫秒级完成。"""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _wait_only_index(client: _FakeGetTaskClient, timeout: int = 5) -> MeiliIndex:
    meili = MeiliIndex.__new__(MeiliIndex)  # 绕过 __init__ 的真实连接
    meili._timeout = timeout
    meili._client = client
    return meili


def test_meili_wait_tolerates_transient_408(monkeypatch) -> None:
    """生产事故回归锚点：重索引负载下 /tasks 轮询 408 是瞬时噪声，不是失败。"""
    import finrag_saturn.adapters.stores.meili_index as meili_mod

    monkeypatch.setattr(meili_mod, "time", _FakeClock())
    client = _FakeGetTaskClient(
        [_FakeApiError(408), _FakeApiError(408), "enqueued", "succeeded"]
    )
    _wait_only_index(client)._wait(_FakeTaskRef(), "add_documents")
    assert client.calls == 4  # 408 未中断等待，直到任务终态


def test_meili_wait_non_408_error_fails_closed(monkeypatch) -> None:
    import finrag_saturn.adapters.stores.meili_index as meili_mod

    monkeypatch.setattr(meili_mod, "time", _FakeClock())
    client = _FakeGetTaskClient([_FakeApiError(401)])
    with pytest.raises(ProviderError, match="任务等待失败"):
        _wait_only_index(client)._wait(_FakeTaskRef(), "add_documents")
    assert client.calls == 1  # 鉴权等真实错误不重试


def test_meili_wait_persistent_408_times_out(monkeypatch) -> None:
    import finrag_saturn.adapters.stores.meili_index as meili_mod

    monkeypatch.setattr(meili_mod, "time", _FakeClock())
    client = _FakeGetTaskClient([_FakeApiError(408)] * 1000)
    with pytest.raises(ProviderError, match="任务等待超时"):
        _wait_only_index(client, timeout=2)._wait(_FakeTaskRef(), "add_documents")
    assert client.calls == 5  # 2s 预算 / 0.5s 轮询


def test_meili_wait_task_failed_status_raises(monkeypatch) -> None:
    import finrag_saturn.adapters.stores.meili_index as meili_mod

    monkeypatch.setattr(meili_mod, "time", _FakeClock())
    client = _FakeGetTaskClient(["failed"])
    with pytest.raises(ProviderError, match="任务失败"):
        _wait_only_index(client)._wait(_FakeTaskRef(), "add_documents")


def _sql(sql: str, params: tuple = ()) -> None:
    import psycopg

    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(sql, params)


def _qdrant_count(qdrant: QdrantIndex) -> int:
    return int(qdrant._client.count(qdrant.collection, exact=True).count)


def _meili_count(meili: MeiliIndex) -> int:
    # 服务端 v1.15.0 quirk（实测）：delete-all 路由完成后 /stats 的
    # numberOfDocuments 不回零（9s 后仍为旧值；按 id/filter 删除则正常），
    # /documents?limit=0 的 total 才是权威计数。
    return int(meili._index().get_documents({"limit": 0}).total)


def _meili_wait(meili: MeiliIndex, task) -> None:
    result = meili._client.wait_for_task(
        task.task_uid, timeout_in_ms=60000, interval_in_ms=50
    )
    assert result.status == "succeeded"


def _mk_index(ctx: dict, embedder: _HashEmbedder | None = None) -> DistributedIndex:
    return DistributedIndex(
        store=ctx["pg"],
        embedder=embedder or _HashEmbedder(),
        qdrant=ctx["qdrant"],
        meili=ctx["meili"],
    )


# ---- 会话级资源：建一次、全程复用、末尾删除（只删本文件资源） ----


@pytest.fixture(scope="session")
def engines() -> Iterator[dict]:
    # 演练库门：本文件只允许 finrag_t2a*（绝不写生产 finrag 库）。
    db_name = urlparse(PG_DSN).path.lstrip("/").split("?")[0]
    assert db_name.startswith("finrag_t2a"), (
        "T2b 引擎集成测试只允许演练库 finrag_t2a*（检查 FINRAG_TEST_PG_DSN）"
    )
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(_REPO, "alembic"))
    command.upgrade(cfg, "head")

    pg = PgStore(PG_DSN, pool_min=2, pool_max=4)
    qdrant = QdrantIndex(
        url=QDRANT_URL, collection=_COLLECTION, timeout=10.0, admin_timeout=120.0
    )
    meili = MeiliIndex(
        url=MEILI_URL, api_key=MEILI_KEY, index_uid=_INDEX_UID, timeout=60.0
    )
    # 一次性吸收集合创建 + payload 索引耗时（演示环境 ~90s 量级）。
    qdrant.ensure_collection(_DIM)
    meili.ensure_index()
    yield {"pg": pg, "qdrant": qdrant, "meili": meili}
    qdrant.recreate(None)  # 只删本文件的集合
    meili.delete_index()  # 只删本文件的 index
    pg.close()


@pytest.fixture()
def ctx(engines: dict) -> Iterator[dict]:
    """每用例复位：PG 清三表 + 双引擎清空（集合被重建型用例删除时先重建）。"""
    _sql("TRUNCATE TABLE chunks, documents, index_state RESTART IDENTITY CASCADE")
    qdrant: QdrantIndex = engines["qdrant"]
    meili: MeiliIndex = engines["meili"]
    from qdrant_client import models

    if not qdrant._client.collection_exists(qdrant.collection):
        # 上一个用例的 rebuild 按设计删除了集合：重建空集合（含 payload 索引）。
        qdrant.recreate(_DIM)
    else:
        records: list[str] = []
        offset = None
        while True:
            points, offset = qdrant._client.scroll(
                qdrant.collection, limit=256, offset=offset
            )
            records.extend(str(p.id) for p in points)
            if offset is None:
                break
        if records:
            qdrant._client.delete(
                collection_name=qdrant.collection,
                points_selector=models.PointIdsList(points=records),
                wait=True,
            )
    meili.clear()
    yield engines


# ---- E2E：接入 → 命中 → 版本补偿 → 重接入 → 删除 → 重建 ----


@_gated
def test_e2e_upsert_hit_compensate_delete_rebuild(ctx: dict) -> None:
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    embedder = _HashEmbedder()
    index = _mk_index(ctx, embedder)

    doc = _doc("d-e2e")
    chunks = _chunks("d-e2e", ["评级 报告 甲", "评级 条款 乙", "评级 偿债 丙"])
    chunks[0].anchor = {"section_path": ["第一章", "第二节"], "clause": "第5条"}
    chunks[1].anchor = {"block_kind": "table"}
    chunks[1].is_table = True
    pg.save_document(doc)

    stats = index.upsert(chunks)
    assert stats.chunk_count == 3 and stats.doc_count == 1
    assert stats.corpus_id == "research" and stats.phase == "indexed"
    # 统计已落 PG 事实源（index_state）
    persisted = pg.index_stats("research")
    assert persisted is not None and persisted.chunk_count == 3

    access = _access()
    bm25_hits = index.search_bm25("评级", top_k=5, access=access)
    vec_hits = index.search_vector(
        embedder.embed_query("评级"), top_k=5, access=access
    )
    assert {h.chunk.id for h in bm25_hits} == {c.id for c in chunks}
    assert {h.chunk.id for h in vec_hits} == {c.id for c in chunks}
    # BM25 原始分不参与拒答阈值；向量路 raw_score=余弦分
    assert all(
        h.route == "bm25" and h.raw_score is None and h.raw_route == ""
        for h in bm25_hits
    )
    assert all(
        h.route == "vector" and h.raw_route == "vector" and h.raw_score is not None
        for h in vec_hits
    )
    # 回源组装带出 PG 侧字段
    assert all(h.chunk.doc_id == "d-e2e" for h in bm25_hits + vec_hits)

    # 权限否定：语料越界 / 级别越界 / 默认拒绝（引擎侧前置过滤 + 空权限短路）
    assert index.search_bm25("评级", top_k=5, access=_access(corpuses={"other"})) == []
    assert index.search_vector(
        embedder.embed_query("评级"), top_k=5, access=_access(corpuses={"other"})
    ) == []
    assert (
        index.search_bm25("评级", top_k=5, access=_access(levels={DataLevel.PUBLIC}))
        == []
    )
    assert index.search_bm25("评级", top_k=5, access=AccessFilter()) == []

    # 点 id 派生契约 + payload 契约（Qdrant）：复合 chunk id → uuid5 稳定点 id
    records = qdrant._client.retrieve(
        qdrant.collection, ids=[_point_id(chunks[0].id)], with_payload=True
    )
    assert [str(r.id) for r in records] == [_point_id(chunks[0].id)]
    payload = records[0].payload
    assert payload["chunk_id"] == chunks[0].id  # 原始复合 id 原样存 payload
    assert payload["doc_id"] == "d-e2e"
    assert payload["corpus_id"] == "research"
    assert payload["data_level"] == "internal"
    assert payload["doc_version"] == 1
    assert payload["seq"] == 0
    assert payload["section_path"] == ["第一章", "第二节"]
    assert payload["clause"] == "第5条"
    table_payload = qdrant._client.retrieve(
        qdrant.collection, ids=[_point_id(chunks[1].id)], with_payload=True
    )[0].payload
    assert table_payload["is_table"] is True
    assert table_payload["section_path"] == [] and table_payload["clause"] is None

    # Meili 文档契约（七字段；searchable 仅 index_text 由 settings 保证）
    meili_doc = meili._index().get_document(chunks[0].id)
    assert meili_doc.chunk_id == chunks[0].id
    assert meili_doc.doc_id == "d-e2e"
    assert meili_doc.corpus_id == "research"
    assert meili_doc.data_level == "internal"
    assert meili_doc.doc_version == 1
    assert meili_doc.seq == 0
    assert "评级" in meili_doc.index_text

    # ---- doc_version 补偿窗口：版本 bump 后旧切片在两路检索中消失 ----
    _sql("UPDATE documents SET version = version + 1 WHERE id = %s", ("d-e2e",))
    assert index.search_bm25("评级", top_k=5, access=access) == []
    assert index.search_vector(
        embedder.embed_query("评级"), top_k=5, access=access
    ) == []

    # ---- 重接入新版本：命中恢复，引擎/PG 版本快照对齐到 2 ----
    v2 = _chunks("d-e2e", ["评级 新版 甲", "评级 新版 乙"])
    index.upsert(v2)
    hits2 = index.search_bm25("评级", top_k=5, access=access)
    assert {h.chunk.id for h in hits2} == {c.id for c in v2}
    assert meili._index().get_document(v2[0].id).doc_version == 2
    assert _qdrant_count(qdrant) == 2 and _meili_count(meili) == 2
    stale_ids = [_point_id(c.id) for c in chunks]
    assert (
        qdrant._client.retrieve(qdrant.collection, ids=stale_ids, with_payload=False)
        == []
    )
    stats = index.upsert([])  # 空批次：仅刷新统计
    assert stats.chunk_count == 2

    # ---- 删除文档：PG 先删，双引擎清干净 ----
    index.delete_document("d-e2e")
    assert pg.count_chunks("research") == 0
    assert _qdrant_count(qdrant) == 0 and _meili_count(meili) == 0
    assert index.search_bm25("评级", top_k=5, access=access) == []
    assert index.search_vector(
        embedder.embed_query("评级"), top_k=5, access=access
    ) == []

    # ---- 从 PG 全量重建：重灌切片后引擎恢复（一致性门） ----
    v3 = _chunks("d-e2e", ["评级 重建 甲"])
    pg.replace_document_chunks(
        "d-e2e", v3, corpus_id="research", data_level=DataLevel.INTERNAL.value
    )
    assert index.search_bm25("评级", top_k=5, access=access) == []  # 引擎仍空
    stats = index.rebuild("*")
    assert stats.chunk_count == 1 and stats.doc_count == 1
    hits3 = index.search_bm25("评级", top_k=5, access=access)
    vec3 = index.search_vector(embedder.embed_query("评级"), top_k=5, access=access)
    assert {h.chunk.id for h in hits3} == {c.id for c in v3}
    assert {h.chunk.id for h in vec3} == {c.id for c in v3}


@_gated
def test_upsert_requires_registered_doc(ctx: dict) -> None:
    index = _mk_index(ctx)
    ghost = _chunks("ghost-doc", ["评级 无人 登记"])
    with pytest.raises(ProviderError, match="切片所属文档未登记：ghost-doc"):
        index.upsert(ghost)
    assert ctx["pg"].count_chunks() == 0
    assert _qdrant_count(ctx["qdrant"]) == 0
    assert _meili_count(ctx["meili"]) == 0


@_gated
def test_reupsert_purges_stale_keeps_reused_ids(ctx: dict) -> None:
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    index = _mk_index(ctx)
    pg.save_document(_doc("d-re"))
    v1 = _chunks("d-re", ["条款 甲", "条款 乙", "条款 丙"])
    index.upsert(v1)
    # 同 id 复用（重试重放语义）+ 新增切片
    kept = v1[1]
    v2 = [kept, *_chunks("d-re", ["条款 丁"])]
    index.upsert(v2)
    assert pg.count_chunks("research") == 2
    assert _qdrant_count(qdrant) == 2 and _meili_count(ctx["meili"]) == 2
    # 被替换的旧点已从引擎清除
    gone = [_point_id(v1[0].id), _point_id(v1[2].id)]
    assert (
        qdrant._client.retrieve(qdrant.collection, ids=gone, with_payload=False) == []
    )
    # 复用 id 不得被误删
    kept_records = qdrant._client.retrieve(
        qdrant.collection, ids=[_point_id(kept.id)], with_payload=True
    )
    assert kept_records and kept_records[0].payload["chunk_id"] == kept.id
    hits = index.search_bm25("条款", top_k=10, access=_access())
    assert {h.chunk.id for h in hits} == {kept.id, v2[1].id}


@_gated
def test_qdrant_real_chunk_id_roundtrip_delete(ctx: dict) -> None:
    """真实格式 chunk id（``{uuid4().hex}-{seq:04d}``）的点级往返（P0 回归）。

    生产事故：复合 chunk id 曾被 ``_point_id`` 直解 UUID 而报「不是合法
    UUID」，8 份文档 upsert 失败。走 QdrantIndex 原生 upsert/search/delete：
    检索回传 payload 原始 chunk_id（回源契约），按 id 删除后该点消失、
    同文档另一点保留（写入与删除共享同一确定性映射）。
    """
    qdrant: QdrantIndex = ctx["qdrant"]
    embedder = _HashEmbedder()
    doc_hex = uuid.uuid4().hex  # 真实 doc.id 形态（uuid4().hex）
    cid_a = f"{doc_hex}-0000"
    cid_b = f"{doc_hex}-0001"
    access = _access()

    def _point(chunk_id: str, text: str, seq: int) -> IndexPoint:
        return IndexPoint(
            chunk_id=chunk_id,
            doc_id=doc_hex,
            corpus_id="research",
            data_level=DataLevel.INTERNAL.value,
            doc_version=1,
            seq=seq,
            vector=embedder.embed_query(text),
        )

    qdrant.upsert_points([_point(cid_a, "评级 报告 甲", 0), _point(cid_b, "评级 条款 乙", 1)])
    assert _qdrant_count(qdrant) == 2

    # 检索回传 payload 中的原始 chunk_id（DistributedIndex 回源依赖）
    hits = qdrant.search(embedder.embed_query("评级"), top_k=10, access=access)
    assert {cid for cid, _ in hits} == {cid_a, cid_b}
    records = qdrant._client.retrieve(
        qdrant.collection, ids=[_point_id(cid_a), _point_id(cid_b)], with_payload=True
    )
    assert {str(r.id) for r in records} == {_point_id(cid_a), _point_id(cid_b)}
    assert all(r.payload["chunk_id"] in {cid_a, cid_b} for r in records)

    # 按原始 chunk id 删除：确定性映射命中同一点，删除后该点消失
    qdrant.delete_points_by_ids([cid_a])
    hits2 = qdrant.search(embedder.embed_query("评级"), top_k=10, access=access)
    assert {cid for cid, _ in hits2} == {cid_b}
    assert _qdrant_count(qdrant) == 1


@_gated
def test_delete_propagation_two_docs_and_drift_sweep(ctx: dict) -> None:
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    index = _mk_index(ctx)
    pg.save_document(_doc("d1"))
    pg.save_document(_doc("d2", corpus_id="bulletin"))
    c1 = _chunks("d1", ["评级 研究 甲"])
    c2 = _chunks("d2", ["评级 公告 乙"])
    index.upsert(c1 + c2)
    assert _qdrant_count(qdrant) == 2 and _meili_count(meili) == 2

    # 引擎 drift：手工塞入 d1 的引擎残留（PG 从未有此 id）
    from qdrant_client import models

    residual_id = uuid.uuid4().hex
    qdrant._client.upsert(
        collection_name=qdrant.collection,
        points=[
            models.PointStruct(
                id=str(uuid.UUID(residual_id)),
                vector=_HashEmbedder().embed_query("评级"),
                payload={
                    "chunk_id": residual_id,
                    "doc_id": "d1",
                    "corpus_id": "research",
                    "data_level": "internal",
                    "doc_version": 1,
                    "seq": 0,
                    "section_path": [],
                    "clause": None,
                    "is_table": False,
                },
            )
        ],
        wait=True,
    )
    _meili_wait(
        meili,
        meili._index().add_documents(
            [
                {
                    "chunk_id": residual_id,
                    "index_text": "评级 残留 丁",
                    "corpus_id": "research",
                    "data_level": "internal",
                    "doc_version": 1,
                    "doc_id": "d1",
                    "seq": 0,
                }
            ]
        ),
    )
    assert _qdrant_count(qdrant) == 3 and _meili_count(meili) == 3

    # 删除 d1：按 id 删除 + doc_id 过滤兜底清除残留，d2 完整保留
    index.delete_document("d1")
    assert pg.count_chunks("research") == 0
    assert pg.count_chunks("bulletin") == 1
    assert _qdrant_count(qdrant) == 1 and _meili_count(meili) == 1
    hits = index.search_bm25("评级", top_k=10, access=_access(corpuses={"bulletin"}))
    assert {h.chunk.id for h in hits} == {c2[0].id}


@_gated
def test_engine_drift_dropped_then_rebuild_heals(ctx: dict) -> None:
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    embedder = _HashEmbedder()
    index = _mk_index(ctx, embedder)
    pg.save_document(_doc("d-drift"))
    chunks = _chunks("d-drift", ["条款 一", "条款 二", "条款 三"])
    index.upsert(chunks)

    # 模拟引擎 drift：PG 删一行，引擎点/文档仍在
    _sql("DELETE FROM chunks WHERE id = %s", (chunks[0].id,))
    hits = index.search_bm25("条款", top_k=10, access=_access())
    vec = index.search_vector(embedder.embed_query("条款"), top_k=10, access=_access())
    assert {h.chunk.id for h in hits} == {c.id for c in chunks[1:]}
    assert {h.chunk.id for h in vec} == {c.id for c in chunks[1:]}

    # 一致性门：rebuild 后引擎恢复到 PG 事实源状态
    stats = index.rebuild("*")
    assert stats.chunk_count == 2
    assert _qdrant_count(qdrant) == 2 and _meili_count(meili) == 2
    hits2 = index.search_bm25("条款", top_k=10, access=_access())
    assert {h.chunk.id for h in hits2} == {c.id for c in chunks[1:]}


@_gated
def test_dim_mismatch_fails_closed_and_rebuild_heals(ctx: dict) -> None:
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    embedder8 = _HashEmbedder()
    index8 = _mk_index(ctx, embedder8)
    pg.save_document(_doc("d-dim1"))
    c1 = _chunks("d-dim1", ["维度 基准 甲", "维度 基准 乙"])
    index8.upsert(c1)

    # 换维 embedding 的新文档接入：fail-closed，绝不静默重建集合
    index9 = _mk_index(ctx, _HashEmbedder(dim=9))
    pg.save_document(_doc("d-dim2"))
    c2 = _chunks("d-dim2", ["维度 冲突 丙"])
    with pytest.raises(ProviderError, match="向量维度"):
        index9.upsert(c2)

    # 引擎未被污染（Qdrant 仍 8 维 2 点；Meili 未收到 upsert）；
    # PG 事实源已收下新切片（引擎一致性由 rebuild 恢复）
    assert _qdrant_count(qdrant) == 2 and _meili_count(meili) == 2
    assert pg.count_chunks() == 3
    hits = index8.search_bm25("维度", top_k=10, access=_access())
    assert {h.chunk.id for h in hits} == {c.id for c in c1}

    # rebuild 全量重嵌入（8 维通道）：引擎恢复完整覆盖 3 切片
    stats = index8.rebuild("*")
    assert stats.chunk_count == 3
    assert _qdrant_count(qdrant) == 3 and _meili_count(meili) == 3
    hits2 = index8.search_bm25("维度", top_k=10, access=_access())
    assert {h.chunk.id for h in hits2} == {c.id for c in c1 + c2}


@_gated
def test_rebuild_empty_pg_clears_collection(ctx: dict) -> None:
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    embedder = _HashEmbedder()
    index = _mk_index(ctx, embedder)
    # ctx 已清库：rebuild → Qdrant 删除集合（只删不建）、Meili 清空文档
    stats = index.rebuild("*")
    assert stats.doc_count == 0 and stats.chunk_count == 0
    assert stats.phase == "indexed"
    assert not qdrant._client.collection_exists(qdrant.collection)
    assert _meili_count(meili) == 0
    # 空引擎检索：集合缺失 404 / 索引空文档路径返回空，不抛错
    assert index.search_vector(
        embedder.embed_query("空"), top_k=5, access=_access()
    ) == []
    assert index.search_bm25("空", top_k=5, access=_access()) == []


@_gated
def test_delete_document_with_missing_engine_resources(ctx: dict) -> None:
    """引擎端资源缺失（集合已删 / index 已删）时删除文档：no-op 不报错。

    回归锚点（真实触发路径）：全新部署后删除从未索引的文档，或 rebuild
    空库按设计删除集合后的删除——Qdrant 404 / Meili index_not_found 必须容忍
    为 no-op（PG 是唯一事实源，引擎允许 drift），否则 PG 行已删而 API 500。
    """
    pg: PgStore = ctx["pg"]
    qdrant: QdrantIndex = ctx["qdrant"]
    meili: MeiliIndex = ctx["meili"]
    embedder = _HashEmbedder()
    index = _mk_index(ctx, embedder)

    # 空库 rebuild：Qdrant 删除集合（只删不建）；Meili 侧彻底删 index，
    # 构造「引擎从未初始化」状态（比 rebuild 只清文档更极端）。
    index.rebuild("*")
    assert not qdrant._client.collection_exists(qdrant.collection)
    meili.delete_index()

    # PG 有文档与切片行、引擎从未写入（反向 drift：removed 将非空）
    pg.save_document(_doc("d-fresh"))
    fresh = _chunks("d-fresh", ["评级 从未索引"])
    pg.replace_document_chunks(
        "d-fresh", fresh, corpus_id="research", data_level=DataLevel.INTERNAL.value
    )
    assert pg.count_chunks("research") == 1

    # 集合/index 缺失：删除不抛错，PG 归零、统计刷新
    index.delete_document("d-fresh")
    assert pg.count_chunks("research") == 0
    stats = pg.index_stats("research")
    assert stats is not None and stats.chunk_count == 0
    assert not qdrant._client.collection_exists(qdrant.collection)
    # 缺失引擎上检索同样不抛错
    assert index.search_bm25("评级", top_k=5, access=_access()) == []
    assert index.search_vector(embedder.embed_query("评级"), top_k=5, access=_access()) == []

    # 恢复 index 供后续用例与 teardown（delete_index 不幂等）
    meili.ensure_index()
