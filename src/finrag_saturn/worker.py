"""T2c arq worker 进程：消费 Valkey 接入队列，串行完成单文档解析/切片/索引。

启动（生产编排须保证 Valkey/PG 先起，本进程 fail-closed）：

    python -m finrag_saturn.worker

装配：``build_ingest_stack``（bootstrap 窄构建）只含 store/storage/index/
ingest，复用与 API 相同的 _build_store/_build_index/_build_loaders/_build_chunker，
但不做任何 API 专用引导副作用（不 seed admin/匿名 grant、不 prune 会话与审计、
不构建 chat/auth/qa）——worker 只消费接入作业。

作业语义（与 ArqIngestRunner 的 job id 方案配套）：
- ``max_jobs=1``：单 worker 串行，等价进程内单 worker 口径；
- ``keep_result=0``：作业完成只删 job key、不写 result key（arq 0.28 的
  result key 会把同 id 重提误挡 keep_result 时长），终态后同 job id 立即
  可重投（版本 +1）；
- 作业异常只记录，绝不向上抛：process 自身是两阶段提交 + 落终态语义，
  向上抛会触发 arq Retry 重复解析且没有收益；对齐进程内 _worker 防御口径。

Valkey/PG 不可达时启动直接报错并以非零码退出（fail-closed），绝不静默
空转。
"""
from __future__ import annotations

import asyncio
import logging
import sys

from arq.worker import run_worker

from finrag_saturn.bootstrap import build_ingest_stack
from finrag_saturn.config import load_app_settings
from finrag_saturn.core.exceptions import IngestError
from finrag_saturn.services.arq_ingest_runner import redis_settings_from

logger = logging.getLogger(__name__)


async def ingest_document(ctx: dict, document_id: str) -> None:
    """单文档接入作业：to_thread 执行同步 IngestService.process。

    失败状态已由 process 落库（failed / 回滚基准），此处只记录日志；
    返回 None（配合 keep_result=0 不写 result key）。
    """
    ingest = ctx["ingest"]
    try:
        await asyncio.to_thread(ingest.process, document_id)
    except IngestError as exc:
        logger.warning("文档接入失败：%s（%s）", document_id, exc)
    except Exception:  # noqa: BLE001 - 防御：单文档异常不得终止 worker
        logger.exception("后台接入出现未捕获异常：%s", document_id)


async def _on_startup(ctx: dict) -> None:
    """窄构建接入栈并放入作业上下文（PG 不可达时抛错 = fail-closed）。"""
    settings = load_app_settings()
    store, ingest = build_ingest_stack(settings)
    ctx["store"] = store
    ctx["ingest"] = ingest
    logger.info(
        "finrag worker 就绪：store=%s index=%s queue=%s",
        settings.store_backend,
        settings.index_backend,
        settings.ingest_queue,
    )


async def _on_shutdown(ctx: dict) -> None:
    store = ctx.get("store")
    if store is not None:
        store.close()
    logger.info("finrag worker 已关闭")


_settings = load_app_settings()


class WorkerSettings:
    """arq WorkerSettings：类属性映射 arq Worker 构造参数（arq CLI 兼容）。

    队列名/超时/Valkey 连接全部来自 Settings（口令只经 RedisSettings
    password 字段，不进 URL/argv/日志）。
    """

    functions = [ingest_document]
    max_jobs = 1
    keep_result = 0
    queue_name = _settings.ingest_queue
    job_timeout = _settings.ingest_job_timeout
    redis_settings = redis_settings_from(_settings)
    on_startup = _on_startup
    on_shutdown = _on_shutdown


def main() -> None:
    """python -m finrag_saturn.worker 入口：启动失败以非零码退出（fail-closed）。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        run_worker(WorkerSettings)
    except Exception as exc:  # noqa: BLE001 - 启动失败统一 fail-closed 报错
        print(f"finrag worker 启动失败（fail-closed）：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
