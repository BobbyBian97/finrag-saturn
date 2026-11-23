"""结构化日志：dev 文本 / prod JSON，自动注入 trace_id/span_id。

仅配置本包 ``finrag`` logger，不影响 uvicorn 自身日志；重复调用幂等。
``monitoring_log_file`` 配置时按大小轮转（50MB x 5，应用内自包含）；
stdout 通道（容器 entrypoint 的 tee 文件）轮转属运维职责，见 deploy/monitoring/README.md。
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from finrag_saturn.observability.tracing import current_span_id, current_trace_id

_LOGGER_NAME = "finrag"

# 文件通道轮转参数：单文件 50MB，保留 5 个备份（.1 ~ .5）。
_ROTATE_MAX_BYTES = 50 * 1024 * 1024
_ROTATE_BACKUPS = 5

_RESERVED: frozenset[str] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
        "trace_id",
        "span_id",
    }
)

_CONFIGURED: tuple[str, str, str] | None = None


def resolve_format(log_format: str, env: str) -> str:
    """auto：开发环境可读文本，生产环境单行 JSON。"""
    normalized = (log_format or "auto").strip().lower()
    if normalized in {"text", "json"}:
        return normalized
    return "json" if (env or "dev").strip().lower() == "prod" else "text"


class TraceContextFilter(logging.Filter):
    """把当前链路/阶段 ID 注入每条日志。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = getattr(record, "trace_id", "") or current_trace_id() or "-"
        record.span_id = getattr(record, "span_id", "") or current_span_id() or "-"
        return True


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for key, value in record.__dict__.items():
        if key in _RESERVED or key.startswith("_"):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            payload[key] = value
    return payload


class JsonFormatter(logging.Formatter):
    """生产日志：一行一个 JSON 对象，便于采集与检索。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": getattr(record, "trace_id", "-"),
            "span_id": getattr(record, "span_id", "-"),
        }
        payload.update(_extras(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """开发日志：紧凑单行 + 结构化附加字段。"""

    def __init__(self) -> None:
        super().__init__(
            "%(asctime)s %(levelname)s %(name)s trace=%(trace_id)s %(message)s",
            datefmt="%H:%M:%S",
        )

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = _extras(record)
        if extras:
            base += " " + " ".join(f"{key}={value}" for key, value in extras.items())
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def configure_logging(
    *,
    level: str = "INFO",
    env: str = "dev",
    log_format: str = "auto",
    log_file: str = "",
) -> None:
    """配置 finrag logger；相同签名重复调用直接返回。"""
    global _CONFIGURED

    resolved = resolve_format(log_format, env)
    level_name = (level or "INFO").strip().upper()
    level_value = getattr(logging, level_name, None)
    if not isinstance(level_value, int):
        level_name, level_value = "INFO", logging.INFO
    signature = (level_name, resolved, log_file)
    if _CONFIGURED == signature:
        return

    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level_value)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter: logging.Formatter = (
        JsonFormatter() if resolved == "json" else TextFormatter()
    )
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 按大小轮转：常驻进程的日志文件不会无限膨胀（50MB x 5 上限 300MB）。
        handlers.append(
            RotatingFileHandler(
                path,
                maxBytes=_ROTATE_MAX_BYTES,
                backupCount=_ROTATE_BACKUPS,
                encoding="utf-8",
            )
        )
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(TraceContextFilter())
        logger.addHandler(handler)

    _CONFIGURED = signature
