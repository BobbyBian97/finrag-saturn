"""arq 队列接入执行器（T2c）：IngestRunnerProtocol 的 Valkey 持久队列实现。

与进程内 :class:`IngestRunner` 同接口（鸭子类型，见 IngestRunnerProtocol）：
``enqueue`` 先按同源在飞去重（命中直接返回、不 prepare）→ 无在飞才
``prepare`` 落 PENDING 行 → 作业投递至 Valkey，由独立 worker 进程
（``python -m finrag_saturn.worker``）消费，多 API 进程共用一条队列。

job id 方案（去重/重提语义）：
- ``_job_id = "ingest:{document_id}"``。prepare 保证同 (corpus_id, source_uri)
  就是同一文档行（重提也复用同一 id，版本 +1），document_id 与 local 模式的
  (corpus_id, source_uri) 在飞去重键等价。
- enqueue 先去重、不扰动在飞 attempt（与本地 IngestRunner 同序）：按本地
  同一去重键推导 source_uri 并查 ``find_document_by_source``，命中在飞行
  （PENDING/PARSING/INDEXING）直接返回 (id, True)——不 prepare、不投递，
  在飞 attempt 快照（base_status 等）与 PARSING 状态原样保留，重复提交/
  客户端重试绝不把恢复基准从上一成功版本改写为 pending；只有无在飞行才
  prepare + 投递。
- 在飞窗口的并发兜底（queued / running / retry）：两个 API 进程同时见到
  「无在飞」时各自 prepare（PG 部分唯一索引 t2c0001 收敛为同一
  document_id）再各自投递，arq 以 job key 原子去重，``enqueue_job`` 对同 id
  返回 None → deduplicated=True，并发重复提交只产生一个作业；
- 终态后重提：worker 侧 ``keep_result=0``，作业完成只删 job key、不写
  result key（arq 0.28 的 result key 会把同 id 重提误挡 keep_result 时长），
  因此同 id 立即可再次入队产生新作业，版本 +1 语义不变；
- worker 宕机期间 job key 仍在（TTL 24h）：recover 重复投递返回 None =
  作业仍在队列中等待，无需重投；job key 过期后（worker 消费时报 job
  expired）投递成功，重新入队。

线程模型：FastAPI 同步端点运行在线程池（无事件循环）。本类懒启动一条
专用 daemon 事件循环线程，所有 arq 调用经 ``run_coroutine_threadsafe``
提交，对调用方线程安全且不污染任何现有事件循环；Valkey 连接池只在
该线程内创建/使用/关闭。Valkey 不可达时 fail-closed 抛 ProviderError，
绝不静默回退进程内队列。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import replace
from typing import Any

from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import IngestError, ProviderError, ValidationError
from finrag_saturn.core.protocols import PersistentStore
from finrag_saturn.services.ingest_runner import IngestRunner
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import DataLevel, ParseStatus

logger = logging.getLogger(__name__)

_TERMINAL_STATES = frozenset({ParseStatus.INDEXED, ParseStatus.FAILED})
# enqueue 去重窗口：命中在飞状态直接返回，绝不 prepare / 投递。
_INFLIGHT_STATES = frozenset(
    {ParseStatus.PENDING, ParseStatus.PARSING, ParseStatus.INDEXING}
)
# arq 作业函数名：worker.py 注册同名协程；载荷只有 document_id。
JOB_FUNCTION = "ingest_document"


def job_id_for(document_id: str) -> str:
    """在飞窗口的 arq _job_id（见模块 docstring 的去重/重提方案）。"""
    return f"ingest:{document_id}"


def redis_settings_from(settings: Settings):  # noqa: ANN201 - arq 类型仅 extra 存在时可用
    """Settings → arq RedisSettings：URL 只承载地址，口令走 password 字段。"""
    from arq.connections import RedisSettings

    parsed = RedisSettings.from_dsn(settings.valkey_url)
    return replace(parsed, password=settings.valkey_password or None)


class ArqIngestRunner:
    """与 IngestRunner 同接口；解析作业由独立 worker 进程串行消费。"""

    def __init__(
        self,
        ingest: IngestService,
        *,
        settings: Settings,
        store: PersistentStore | None = None,
        poll_interval: float = 0.2,
    ) -> None:
        self.ingest = ingest
        self.store = store or ingest.store
        self.settings = settings
        self._poll_interval = max(0.02, poll_interval)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._loop_thread: threading.Thread | None = None
        # 仅事件循环线程内访问（懒创建/关闭）。
        self._pool: Any = None

    # ---- 对外接口（IngestRunnerProtocol）----

    def enqueue(
        self,
        source: str | None = None,
        *,
        file_id: str | None = None,
        corpus_id: str,
        title: str | None = None,
        data_level: str | DataLevel = DataLevel.INTERNAL,
        created_by: str = "",
        effective_date: str | None = None,
        expiry_date: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> tuple[str, bool]:
        """先按同源在飞去重，再 prepare 落 PENDING 行并投递；返回 (id, 去重)。

        与 IngestRunner.enqueue 同序（逐字对齐）：先以本地同一去重键推导
        source_uri 并查 ``find_document_by_source``，命中在飞（PENDING /
        PARSING / INDEXING）直接返回 (existing.id, True)——不 prepare、
        不投递，绝不把在飞 attempt 快照的 base_status 重写为本次提交，也
        不把 PARSING 打回 PENDING；终态（INDEXED / FAILED）后重提照常
        prepare + 投递新作业（版本 +1）。两个 API 进程同时见到「无在飞」的
        并发窗口由 PG 部分唯一索引（t2c0001）在 prepare 内收敛为同一
        document_id，再由 arq job id 去重兜底为单个作业。
        """
        # 复用本地同一推导（file_id → upload://、否则 source，二者都缺时同
        # 文案 ValidationError），结构上杜绝两个 runner 的键语义漂移。
        source_uri = IngestRunner._dedupe_key(corpus_id, source, file_id)[1]
        existing = self.store.find_document_by_source(corpus_id, source_uri)
        if existing is not None and existing.parse_status in _INFLIGHT_STATES:
            return existing.id, True
        document_id = self.ingest.prepare(
            source,
            file_id=file_id,
            corpus_id=corpus_id,
            title=title,
            data_level=data_level,
            created_by=created_by,
            effective_date=effective_date,
            expiry_date=expiry_date,
            meta=meta,
        )
        job = self._submit(document_id)
        return document_id, job is None

    def run_sync(
        self,
        source: str | None = None,
        *,
        file_id: str | None = None,
        corpus_id: str,
        title: str | None = None,
        data_level: str | DataLevel = DataLevel.INTERNAL,
        created_by: str = "",
        effective_date: str | None = None,
        expiry_date: str | None = None,
        meta: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> str:
        """同步接入：投递后轮询 PG 至终态，失败抛 IngestError（文案对齐 local）。"""
        document_id, _ = self.enqueue(
            source,
            file_id=file_id,
            corpus_id=corpus_id,
            title=title,
            data_level=data_level,
            created_by=created_by,
            effective_date=effective_date,
            expiry_date=expiry_date,
            meta=meta,
        )
        if not self.wait(document_id, timeout):
            raise IngestError("文档接入等待超时；后台任务仍可能在执行，请稍后查询状态")
        doc = self.store.get_document(document_id)
        if doc is None:
            raise IngestError("文档接入失败：文档已不存在")
        if doc.parse_status not in _TERMINAL_STATES:
            raise IngestError(f"文档接入未完成，当前状态：{doc.parse_status.value}")
        self.ingest.raise_if_failed(document_id)
        return document_id

    def _job_is_active(self, document_id: str) -> bool:
        """作业是否仍在队列/执行中（arq job 状态）。

        无法判定（Valkey 不可达、arq 不可用等）时按活跃处理：宁可暂缓恢复，
        也不能误杀仍在写切片的 worker。崩溃 worker 的 in-progress 锁会按
        job timeout 过期，之后状态变为 not_found，可安全裁决为中断。
        """
        try:
            from arq.jobs import Job, JobStatus

            async def _status():
                pool = await self._get_pool()
                job = Job(
                    job_id_for(document_id),
                    pool,
                    _queue_name=self.settings.ingest_queue,
                )
                return await job.status()

            status = self._call_loop(_status(), timeout=5.0)
        except Exception:  # noqa: BLE001 - 状态不可判定时保守跳过恢复
            logger.warning(
                "无法确认 arq 作业状态，保守跳过恢复：%s",
                document_id,
                exc_info=True,
            )
            return True
        return status in {
            JobStatus.queued,
            JobStatus.deferred,
            JobStatus.in_progress,
            JobStatus.complete,
        }

    def recover(self) -> list[str]:
        """启动恢复：PENDING 重新投递（幂等），PARSING/INDEXING 裁决中断。

        统计与日志口径对齐 IngestRunner.recover：
        - pending → enqueue_job；已在队列（返回 None）不计入 resumed；
          Valkey 不可达时保留 PENDING 并继续启动（不阻断 API/问答）；
        - parsing/indexing → 先查 arq 作业状态；仍在队列/执行中则跳过，
          只有作业已不存在时才 resolve_interrupted；
        - 行在扫描后被删除 → missing，仅 info 日志。
        """
        resumed: list[str] = []
        restored = 0
        interrupted = 0
        missing = 0
        deferred = 0
        for doc in self.store.list_documents():
            if doc.parse_status is ParseStatus.PENDING:
                try:
                    if self._submit(doc.id) is not None:
                        resumed.append(doc.id)
                except Exception as exc:  # noqa: BLE001 - 单个文档失败不得阻断启动
                    deferred += 1
                    logger.warning(
                        "启动恢复：pending 文档投递失败，保留待下次重试：%s（%s）",
                        doc.id,
                        exc,
                    )
            elif doc.parse_status in (ParseStatus.PARSING, ParseStatus.INDEXING):
                if self._job_is_active(doc.id):
                    logger.info(
                        "启动恢复：跳过仍在队列/执行的文档：%s", doc.id
                    )
                    continue
                # 列表快照可能已过期：worker 可能恰在快照后完成并删除 job key
                # （keep_result=0），必须先重读行，终态行绝不能判为中断。
                current = self.store.get_document(doc.id)
                if current is None:
                    missing += 1
                    continue
                if current.parse_status in _TERMINAL_STATES:
                    continue
                outcome = self.ingest.resolve_interrupted(doc.id)
                if outcome == "restored":
                    restored += 1
                elif outcome == "missing":
                    missing += 1
                else:
                    interrupted += 1
        if resumed:
            logger.info("启动恢复：重新入队 %d 个 pending 文档", len(resumed))
        if deferred:
            logger.warning(
                "启动恢复：%d 个 pending 文档因队列不可用暂缓投递", deferred
            )
        if restored:
            logger.warning(
                "启动恢复：%d 个 parsing 文档已恢复上一成功版本", restored
            )
        if interrupted:
            logger.warning("启动恢复：%d 个中断文档已置 failed", interrupted)
        if missing:
            logger.info("启动恢复：%d 个文档恢复时已不存在，跳过", missing)
        return resumed

    def wait(self, document_id: str, timeout: float | None = None) -> bool:
        """轮询 PG 状态至终态；超时返回 False（不依赖 Valkey，纯事实源读取）。"""
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            doc = self.store.get_document(document_id)
            if doc is None or doc.parse_status in _TERMINAL_STATES:
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(self._poll_interval)

    def shutdown(self, timeout: float = 5.0) -> None:
        """关闭 Valkey 连接池与专用事件循环线程（进程退出不阻塞，daemon）。"""
        with self._lock:
            thread = self._loop_thread
            self._loop_thread = None
        if thread is None:
            return
        loop = self._loop
        if loop is not None:
            future = asyncio.run_coroutine_threadsafe(self._shutdown_pool(), loop)
            try:
                future.result(timeout)
            except Exception:  # noqa: BLE001 - 关闭尽力而为，失败不阻塞退出
                logger.warning("关闭 Valkey 连接池超时/失败", exc_info=True)
        thread.join(timeout)

    # ---- 内部实现 ----

    def _submit(self, document_id: str) -> Any:
        """投递作业；返回 arq Job（新投）或 None（同 id 在飞被去重）。

        Valkey 不可达 → ProviderError（fail-closed）。此时 PENDING 行已落库，
        待下次启动 recover 重投，绝不静默丢弃或回退进程内解析。
        """
        try:
            return self._call_loop(self._enqueue_job(document_id))
        except (IngestError, ProviderError, ValidationError):
            raise
        except Exception as exc:  # noqa: BLE001 - 对外统一 fail-closed 报错
            raise ProviderError(
                f"接入作业投递失败（Valkey 不可达？document_id={document_id}）：{exc}"
            ) from exc

    async def _enqueue_job(self, document_id: str) -> Any:
        pool = await self._get_pool()
        return await pool.enqueue_job(
            JOB_FUNCTION,
            document_id,
            _job_id=job_id_for(document_id),
        )

    async def _get_pool(self) -> Any:
        """事件循环线程内懒创建 arq 连接池（串行执行，天然防并发双建）。"""
        if self._pool is None:
            from arq.connections import create_pool

            self._pool = await create_pool(
                redis_settings_from(self.settings),
                default_queue_name=self.settings.ingest_queue,
            )
        return self._pool

    async def _shutdown_pool(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None
        if self._stop_event is not None:
            self._stop_event.set()

    def _call_loop(self, coro: Any, timeout: float = 60.0) -> Any:
        """把协程提交到专用事件循环线程并等待结果（线程安全）。"""
        self._ensure_loop()
        loop = self._loop
        if loop is None or loop.is_closed():  # pragma: no cover - 竞态防御
            raise ProviderError("arq 事件循环线程已关闭，无法投递作业")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout)
        except TimeoutError as exc:
            future.cancel()
            raise ProviderError(
                "接入作业投递超时（Valkey 未在限期内响应）"
            ) from exc

    def _ensure_loop(self) -> None:
        with self._lock:
            if (
                self._loop_thread is not None
                and self._loop_thread.is_alive()
                and self._loop is not None
                and not self._loop.is_closed()
            ):
                return
            ready = threading.Event()
            self._loop_thread = threading.Thread(
                target=self._loop_main,
                args=(ready,),
                name="finrag-arq-pool",
                daemon=True,
            )
            self._loop_thread.start()
            if not ready.wait(10.0):  # pragma: no cover - 线程启动失败防御
                raise ProviderError("arq 事件循环线程启动超时")

    def _loop_main(self, ready: threading.Event) -> None:
        async def _run() -> None:
            self._loop = asyncio.get_running_loop()
            self._stop_event = asyncio.Event()
            ready.set()
            await self._stop_event.wait()

        try:
            asyncio.run(_run())
        finally:
            self._loop = None
