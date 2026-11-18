"""异步接入执行器：进程内单 worker 串行解析，按来源去重并支持重启恢复。

约束：单进程、单 worker。多 uvicorn worker 或多实例部署时，同一来源可能被
不同进程重复解析；生产部署须保持单进程（或后续引入外部分布式队列）。
T2c：``FINRAG_QUEUE_BACKEND=arq`` 时改用 ``ArqIngestRunner``（Valkey 持久
队列 + 独立 worker 进程），二者共同满足 :class:`IngestRunnerProtocol`。
"""
from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

from finrag_saturn.core.exceptions import IngestError, ValidationError
from finrag_saturn.core.protocols import PersistentStore
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import DataLevel, ParseStatus

logger = logging.getLogger(__name__)

_TERMINAL_STATES = frozenset({ParseStatus.INDEXED, ParseStatus.FAILED})


class IngestRunnerProtocol(Protocol):
    """API 侧接入执行器契约（IngestRunner / ArqIngestRunner 鸭子类型共用）。

    ``Container.ingest_runner`` 以本协议注解；documents 路由只依赖这五个
    方法，实现可替换（local 单进程 / arq 多进程队列）。
    """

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
        """prepare 落 PENDING 行并入队；返回 (document_id, deduplicated)。"""
        ...  # pragma: no cover - 协议注解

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
        """同步接入：入队后等待终态；失败抛 IngestError。"""
        ...  # pragma: no cover - 协议注解

    def recover(self) -> list[str]:
        """启动恢复：PENDING 重投，中断状态裁决；返回重新入队的 document_id。"""
        ...  # pragma: no cover - 协议注解

    def wait(self, document_id: str, timeout: float | None = None) -> bool:
        """等待文档终态；超时返回 False。"""
        ...  # pragma: no cover - 协议注解

    def shutdown(self, timeout: float = 5.0) -> None:
        """停止执行器（进程内 worker / 连接池），可选。"""
        ...  # pragma: no cover - 协议注解


@dataclass
class _Job:
    """在飞任务：document_id 与去重键；done 供测试/调用方确定性等待。"""

    document_id: str
    key: tuple[str, str]
    done: threading.Event = field(default_factory=threading.Event)


class IngestRunner:
    """queue.Queue + 单 daemon worker；首次入队时懒启动线程。"""

    def __init__(
        self, ingest: IngestService, *, store: PersistentStore | None = None
    ) -> None:
        self.ingest = ingest
        self.store = store or ingest.store
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._inflight: dict[tuple[str, str], _Job] = {}
        self._doc_jobs: dict[str, _Job] = {}
        self._thread: threading.Thread | None = None

    # ---- 对外接口 ----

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
        """登记并入队；返回 (document_id, deduplicated)。

        同 (corpus_id, source_uri) 在飞期间重复提交返回同一 document_id 且
        deduplicated=True，不会二次解析；终态后重提按版本 +1 语义新建版本。
        """
        key = self._dedupe_key(corpus_id, source, file_id)
        with self._lock:
            job = self._inflight.get(key)
            if job is not None:
                return job.document_id, True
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
            job = _Job(document_id=document_id, key=key)
            self._inflight[key] = job
            self._doc_jobs[document_id] = job
            self._ensure_worker_locked()
            self._queue.put(document_id)
            return document_id, False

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
        """同步接入：入队后等待终态，失败抛 IngestError。

        与异步端点共享同一单 worker 队列与在飞去重：同源异步任务在飞时，同步
        请求复用同一任务并等待其结果，不会重复 load；同步请求可能排在已在飞的
        异步任务之后串行执行。
        """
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
            raise IngestError(
                f"文档接入未完成，当前状态：{doc.parse_status.value}"
            )
        self.ingest.raise_if_failed(document_id)
        return document_id

    def recover(self) -> list[str]:
        """启动恢复（进程内首个依赖容器的请求时触发）：attempt 感知。

        - pending：重新入队，解析成功才版本 +1；
        - parsing 且 attempt 非 committing：恢复 base_status（旧版本/切片保留），
          写入“服务重启中断”；
        - indexing / attempt.status=committing：旧切片可能已删，置 failed。
        """
        resumed: list[str] = []
        restored = 0
        interrupted = 0
        missing = 0
        with self._lock:
            for doc in self.store.list_documents():
                if doc.parse_status is ParseStatus.PENDING:
                    key = (doc.corpus_id, doc.source_uri)
                    if key in self._inflight or doc.id in self._doc_jobs:
                        continue
                    job = _Job(document_id=doc.id, key=key)
                    self._inflight[key] = job
                    self._doc_jobs[doc.id] = job
                    self._queue.put(doc.id)
                    resumed.append(doc.id)
                elif doc.parse_status in (
                    ParseStatus.PARSING,
                    ParseStatus.INDEXING,
                ):
                    outcome = self.ingest.resolve_interrupted(doc.id)
                    if outcome == "restored":
                        restored += 1
                    elif outcome == "missing":
                        missing += 1
                    else:
                        interrupted += 1
            if resumed:
                self._ensure_worker_locked()
        if resumed:
            logger.info("启动恢复：重新入队 %d 个 pending 文档", len(resumed))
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
        """等待指定文档处理完成（终态）；超时返回 False。"""
        with self._lock:
            job = self._doc_jobs.get(document_id)
        if job is not None:
            return job.done.wait(timeout)
        doc = self.store.get_document(document_id)
        return doc is None or doc.parse_status in _TERMINAL_STATES

    def shutdown(self, timeout: float = 5.0) -> None:
        """停止 worker（可选；worker 为 daemon，进程退出不阻塞）。"""
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is None:
            return
        self._queue.put(None)
        thread.join(timeout)

    # ---- 内部实现 ----

    @staticmethod
    def _dedupe_key(
        corpus_id: str, source: str | None, file_id: str | None
    ) -> tuple[str, str]:
        if file_id:
            return corpus_id, f"upload://{file_id}"
        if source is None:
            raise ValidationError("必须提供服务器路径 source 或已上传文件 file_id")
        return corpus_id, str(source)

    def _ensure_worker_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._worker, name="finrag-ingest", daemon=True
        )
        self._thread.start()

    def _worker(self) -> None:
        while True:
            document_id = self._queue.get()
            try:
                if document_id is None:
                    return
                try:
                    self.ingest.process(document_id)
                except IngestError as exc:
                    logger.warning("文档接入失败：%s（%s）", document_id, exc)
                except Exception:  # noqa: BLE001 - 防御：单文档异常不得终止 worker
                    logger.exception("后台接入出现未捕获异常：%s", document_id)
            finally:
                self._queue.task_done()
                if document_id is not None:
                    self._complete(document_id)

    def _complete(self, document_id: str) -> None:
        with self._lock:
            job = self._doc_jobs.pop(document_id, None)
            if job is not None:
                self._inflight.pop(job.key, None)
        if job is not None:
            job.done.set()
