"""配置：Settings 数据类 + FINRAG_ 前缀环境变量 / .env 解析。零框架依赖（NF-07/NF-08）。

.env 仅由应用入口经 ``load_app_settings()`` 加载；``Settings.from_env()`` 默认不读
当前目录 .env，真实环境变量始终优先，且加载过程不写入 ``os.environ``。
"""
from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlparse

from finrag_saturn.core.ingest.tokens import PREFIX_RESERVE_CHARS

_PREFIX = "FINRAG_"

# 等保三级/网络安全法最低审计留存：180 天；配置层强制，禁止调低。
AUDIT_RETENTION_MIN_DAYS = 180

_INT_FIELDS = frozenset({
    "embedding_dim",
    "embedding_batch_size",
    "embedding_num_gpu",
    "chunk_size",
    "chunk_overlap",
    "chunk_max_tokens",
    "chunk_table_max_tokens",
    "chunk_table_max_rows",
    "top_k",
    "candidate_k",
    "rrf_k",
    "max_context_chars",
    "max_history_messages",
    "audit_retention_days",
    "server_port",
    "max_retries",
    "auth_session_hours",
    "auth_idle_minutes",
    "auth_max_failures",
    "auth_lock_minutes",
    "password_rotation_days",
    "max_upload_bytes",
    "max_request_bytes",
    "storage_max_retries",
    "rate_limit_anonymous_qpm",
    "rate_limit_auth_cpm",
    "rate_limit_login_per_min",
    "pg_pool_min",
    "pg_pool_max",
    "monitoring_slow_ms",
    "monitoring_max_traces",
    "monitoring_max_samples",
})
_FLOAT_FIELDS = frozenset(
    {
        "refusal_min_score",
        "timeout",
        "storage_timeout",
        "ingest_sync_timeout",
        "chunk_token_safety",
        "chunk_chars_per_token",
        "stream_read_timeout",
        "qdrant_timeout",
        "qdrant_admin_timeout",
        "meili_timeout",
        "meili_search_timeout",
        "ingest_job_timeout",
        "monitoring_sample_rate",
    }
)
_BOOL_FIELDS = frozenset({
    "embedding_enable",
    "rerank_enable",
    "trust_proxy",
    "storage_use_path_style",
    "storage_verify_tls",
    "storage_auto_create_bucket",
    "storage_delete_on_document_delete",
    "chunk_structure_enable",
    "chunk_context_prefix_enable",
    "chunk_keep_table_whole",
    "stream_enable",
    "totp_enable",
    "monitoring_enable",
})

_STORAGE_BACKENDS = frozenset({"local", "minio"})
_STORE_BACKENDS = frozenset({"sqlite", "postgres"})
_INDEX_BACKENDS = frozenset({"local", "distributed"})
_QUEUE_BACKENDS = frozenset({"local", "arq"})
_ENV_ALIASES = {
    "prod": "prod",
    "production": "prod",
    "dev": "dev",
    "development": "dev",
}


def _normalize_env(value: str) -> str:
    """env 取值统一小写并折叠别名（production→prod）。

    prod 分支控制 fail-closed 身份、/docs 关闭等安全行为，绝不能因
    ``FINRAG_ENV=PROD/production`` 之类拼写差异静默退化为 dev。
    """
    normalized = (value or "").strip().lower()
    return _ENV_ALIASES.get(normalized, normalized)


def _strip_env_comment(raw_value: str) -> str:
    """剥离引号外的行内注释：``#`` 仅在其前为空白时视为注释起点。"""
    quote = ""
    for index, char in enumerate(raw_value):
        if quote:
            if char == quote:
                quote = ""
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" and index > 0 and raw_value[index - 1].isspace():
            return raw_value[:index]
    return raw_value


def _read_env_file(path: str | Path) -> dict[str, str]:
    """读取 FINRAG_ 前缀的 KEY=VALUE 文件；不修改进程环境。

    支持 UTF-8 BOM、空行、# 注释、``export`` 前缀、单/双引号与行内 " #" 注释。
    先剥离引号外的行内注释，再去成对引号，避免 ``KEY="a b" # note`` 把引号留在值里。
    """
    values: dict[str, str] = {}
    with open(path, encoding="utf-8-sig") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, separator, raw_value = line.partition("=")
            key = key.strip()
            if not separator or not key.startswith(_PREFIX):
                continue
            value = _strip_env_comment(raw_value).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            values[key[len(_PREFIX):].lower()] = value
    return values


@dataclass(frozen=True)
class Settings:
    """全量运行配置。默认值与 .env.example 一致。"""

    env: str = "dev"
    data_dir: str = "data"
    db_path: str = "data/finrag.db"

    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    chat_model: str = "gpt-4o-mini"

    embedding_enable: bool = True
    embedding_base_url: str = ""  # 留空复用 base_url
    embedding_api_key: str = ""  # 留空复用 api_key
    # 默认对齐 .env.example 的自建 Ollama（bge-m3 / 1024 维）；云端
    # OpenAI 兼容端点需显式覆盖 model/dim。
    embedding_model: str = "bge-m3"
    embedding_dim: int = 1024
    embedding_batch_size: int = 32
    # Ollama 专用：>=0 时随请求发送 options.num_gpu；-1 = 不发送（其他兼容端点）。
    embedding_num_gpu: int = 0

    rerank_enable: bool = False
    rerank_model: str = ""

    chunk_size: int = 800
    chunk_overlap: int = 120
    chunk_max_tokens: int = 1024
    chunk_table_max_tokens: int = 1500
    chunk_table_max_rows: int = 40
    chunk_token_safety: float = 0.85
    chunk_chars_per_token: float = 1.0
    chunk_structure_enable: bool = True
    chunk_context_prefix_enable: bool = True
    # 表格按行组切分；关闭后退回旧窗口行为（应急回滚，不写表头/行区间）。
    chunk_keep_table_whole: bool = True
    top_k: int = 5
    candidate_k: int = 30
    rrf_k: int = 60
    max_context_chars: int = 8000
    max_history_messages: int = 10
    refusal_min_score: float = 0.0

    # T0-5 流式：SSE 开关与读超时（秒）。服务端在检索/重排完成后才发首个
    # delta，rerank-on 实测 104–116s，30s 会在检索阶段误断流；180s 覆盖
    # 冷载与重排余量（R7 生产口径）。
    stream_enable: bool = True
    stream_read_timeout: float = 180.0

    # T0-4 API 面：CORS 白名单（逗号分隔；空=不下发 CORS 头）与按身份限流
    cors_allow_origins: str = ""
    rate_limit_anonymous_qpm: int = 10
    rate_limit_auth_cpm: int = 60
    # 登录端点独立按 IP 限速：抵御口令爆破 / PBKDF2 资源耗尽 / 锁定 DoS。
    # 注意 Streamlit 的服务端登录共用容器 IP；30/min 避免少量并发登录误伤，
    # 单账号暴力破解仍由 5 次锁定兜底。
    rate_limit_login_per_min: int = 30

    auth_mode: str = "local"  # local | sso（TQ-6）
    audit_retention_days: int = 180
    disclaimer_text: str = "由 AI 生成，仅供参考，以原文为准"

    # T3 TOTP 双因素（RFC 6238）：默认关闭；仅 sysadmin/secadmin 可绑定。
    # 关闭时登录/接口行为与现状逐字节一致（不产生任何 TOTP 查询）。
    totp_enable: bool = False
    totp_issuer: str = "FinRAG-Saturn"  # otpauth 展示名（管理端绑定用）
    # 3a TOTP 密钥加密主密钥（base64，32 字节，openssl rand -base64 32）。
    # prod 必填（缺失即配置校验失败，fail-closed：迁移后库内全为密文，缺钥
    # 即不可用）；dev/test 可缺省——缺省时 totp_secret 以明文落库（一次性
    # 警告），兼容既有本地库与单测。值绝不回显/入 git。
    totp_enc_key: str = field(default="", repr=False)

    # 认证与会话（等保三级；.env.example 注明的下限不得调低）
    auth_session_hours: int = 8
    auth_idle_minutes: int = 30
    auth_max_failures: int = 5
    auth_lock_minutes: int = 30
    password_rotation_days: int = 90
    trust_proxy: bool = False  # 仅反向代理可信时开启，用于解析 X-Forwarded-For
    admin_password: str = field(default="", repr=False)  # 仅首次引导 admin 账号

    server_host: str = "127.0.0.1"
    server_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"
    timeout: float = 60.0
    max_retries: int = 3
    # 同步接入端点最多等待时长（秒）；超时返回 400，后台任务继续执行。
    ingest_sync_timeout: float = 900.0

    # 文件存储（管理端上传；minio 默认，改配置切 local）
    storage_backend: str = "minio"
    storage_local_root: str = ""  # 留空 {data_dir}/files
    storage_endpoint: str = "http://127.0.0.1:9000"  # MinIO/S3：http(s)://host:port
    storage_bucket: str = "finrag"
    storage_access_key: str = field(default="", repr=False)
    storage_secret_key: str = field(default="", repr=False)
    storage_region: str = "us-east-1"
    storage_use_path_style: bool = True
    storage_verify_tls: bool = True
    storage_prefix: str = "finrag"
    storage_auto_create_bucket: bool = True
    storage_delete_on_document_delete: bool = False
    storage_timeout: float = 5.0  # MinIO 连接/读取超时（秒），避免宕机时长时间阻塞
    storage_max_retries: int = 1  # botocore 重试次数（max_attempts）
    max_upload_bytes: int = 52428800  # 50 MiB
    # 非上传接口的请求体上限（认证前强制执行，抵御未认证内存/磁盘耗尽）。
    max_request_bytes: int = 1048576  # 1 MiB
    upload_temp_dir: str = ""  # 留空 {data_dir}/tmp；禁止系统临时目录

    # T2a 存储后端（默认 sqlite 不变；postgres = PG 唯一事实源）
    store_backend: str = "sqlite"
    pg_dsn: str = field(default="", repr=False)  # 含口令，绝不回显
    pg_pool_min: int = 2
    pg_pool_max: int = 10

    # T2b 索引后端（默认 local 不变；distributed = Qdrant/Meili 分布式检索）
    # distributed 仅支持 postgres 事实源且要求 embedding（向量由 Qdrant 承担）；
    # 引擎不可达 fail-closed，绝不静默回退 local。
    index_backend: str = "local"
    qdrant_url: str = "http://127.0.0.1:6333"
    # 3b Qdrant API Key（FINRAG_QDRANT_API_KEY；与容器 secret qdrant_api_key
    # 同值）。空 = 引擎未启用鉴权（保持兼容）；Qdrant 开启鉴权后应用必须
    # 持此键，否则构造即 fail-closed。值绝不回显/入 git。
    qdrant_api_key: str = field(default="", repr=False)
    qdrant_collection: str = "finrag_chunks"
    # 检索/点级操作热路径超时（秒）。
    # 冷索引首查可能触发磁盘加载/索引构建；10s 在 5400rpm HDD 上会瞬态超时，
    # 30s 给足冷路径余量（热路径仍由连接超时约束）。
    qdrant_timeout: float = 30.0
    # 集合生命周期/payload 索引超时（秒）：Podman/WSL 演练环境实测集合创建
    # ~9-13s、单个 payload 索引 ~9-21s（fsync 主导），缺省须容忍。
    qdrant_admin_timeout: float = 60.0
    meili_url: str = "http://127.0.0.1:7700"
    meili_master_key: str = field(default="", repr=False)  # 绝不回显
    meili_index: str = "finrag_chunks"
    meili_timeout: float = 30.0
    # 检索热路径独立短超时：写/任务等待仍用 meili_timeout（大批量可达分钟级）。
    meili_search_timeout: float = 10.0

    # T2c 队列后端（默认 local 不变；arq = Valkey 持久队列 + 独立 worker 进程）。
    # arq 仅支持 postgres 事实源（多 API 进程并发接入靠 PG 唯一约束去重）；
    # Valkey 不可达 fail-closed，绝不静默回退进程内队列。
    queue_backend: str = "local"
    valkey_url: str = "redis://127.0.0.1:6379/0"
    valkey_password: str = field(default="", repr=False)  # 口令绝不回显
    ingest_queue: str = "finrag:ingest"  # arq 作业队列名（测试用独立名）
    ingest_job_timeout: float = 3600.0  # 单作业最长执行秒数（worker 侧 job_timeout）

    # T2c：重排序独立端点（默认空 = 复用 base_url，保持既有行为）
    rerank_base_url: str = ""

    # --- 链路监控（T3：全链路追踪 / 指标 / 结构化日志）---
    monitoring_enable: bool = True  # 总开关：关闭后零埋点开销
    monitoring_log_level: str = "INFO"
    monitoring_log_format: str = "auto"  # auto | text | json（auto：dev 文本 / prod JSON）
    monitoring_log_file: str = ""  # 可选：额外落文件（生产建议）
    monitoring_sample_rate: float = -1.0  # 负数=按环境自动（dev 1.0 / prod 0.2）
    monitoring_slow_ms: int = 3000  # 慢请求/慢阶段告警阈值（毫秒）
    monitoring_max_traces: int = 500  # 内存保留的最近链路数
    monitoring_max_samples: int = 2000  # 每个指标保留的样本数（分位数）

    def __post_init__(self) -> None:
        normalized_env = _normalize_env(self.env)
        if normalized_env not in {"dev", "prod"}:
            raise ValueError(
                f"FINRAG_ENV 仅支持 dev/prod（当前 {self.env!r}）；"
                "未知值不得静默按 dev 处理"
            )
        if normalized_env != self.env:
            object.__setattr__(self, "env", normalized_env)
        if self.embedding_num_gpu < -1:
            raise ValueError("FINRAG_EMBEDDING_NUM_GPU 必须 >= -1")
        if self.auth_mode not in {"local", "sso"}:
            raise ValueError("FINRAG_AUTH_MODE 仅支持 local/sso")
        if self.auth_mode == "sso":
            # 未实现的配置不得静默按 local 运行（会被误认为企业 SSO 已生效）。
            raise ValueError(
                "FINRAG_AUTH_MODE=sso 尚未接入；请保持 local，待 SSO 实现后再启用"
            )
        if self.chunk_size < 1:
            raise ValueError("FINRAG_CHUNK_SIZE 必须 ≥1")
        if self.chunk_overlap < 0 or (
            self.chunk_size > 1 and self.chunk_overlap > self.chunk_size // 2
        ):
            raise ValueError(
                "FINRAG_CHUNK_OVERLAP 必须在 0..FINRAG_CHUNK_SIZE//2 之间"
            )
        if self.chunk_max_tokens < 64:
            raise ValueError("FINRAG_CHUNK_MAX_TOKENS 不得低于 64")
        if self.chunk_table_max_tokens < 64:
            raise ValueError("FINRAG_CHUNK_TABLE_MAX_TOKENS 不得低于 64")
        # N4：前缀关闭时同样要保证字符预算不因 floor 突破 token 硬预算。
        # PREFIX_RESERVE_CHARS 已覆盖 100 字前缀 + "【】\n" 3 个包装字符。
        prefix_reserve_chars = PREFIX_RESERVE_CHARS
        min_budget_chars = (
            prefix_reserve_chars + 64
            if self.chunk_context_prefix_enable
            else 64
        )
        prefix_note = (
            f"（前缀开关下需为前缀预留 {prefix_reserve_chars} 字符）"
            if self.chunk_context_prefix_enable
            else ""
        )
        if self.chunk_max_tokens * self.chunk_chars_per_token < min_budget_chars:
            raise ValueError(
                "FINRAG_CHUNK_MAX_TOKENS × FINRAG_CHUNK_CHARS_PER_TOKEN 不得小于 "
                f"{min_budget_chars}{prefix_note}"
            )
        if (
            self.chunk_table_max_tokens * self.chunk_chars_per_token
            < min_budget_chars
        ):
            raise ValueError(
                "FINRAG_CHUNK_TABLE_MAX_TOKENS × FINRAG_CHUNK_CHARS_PER_TOKEN "
                f"不得小于 {min_budget_chars}{prefix_note}"
            )
        if not 1 <= self.chunk_table_max_rows <= 10000:
            raise ValueError("FINRAG_CHUNK_TABLE_MAX_ROWS 必须在 1..10000 之间")
        if not 0.5 <= self.chunk_token_safety <= 1.0:
            raise ValueError("FINRAG_CHUNK_TOKEN_SAFETY 必须在 0.5..1.0 之间")
        if not 0.5 <= self.chunk_chars_per_token <= 4.0:
            raise ValueError("FINRAG_CHUNK_CHARS_PER_TOKEN 必须在 0.5..4.0 之间")
        if self.stream_read_timeout <= 0:
            raise ValueError("FINRAG_STREAM_READ_TIMEOUT 必须为正数（秒）")
        if (
            self.rate_limit_anonymous_qpm <= 0
            or self.rate_limit_auth_cpm <= 0
            or self.rate_limit_login_per_min <= 0
        ):
            raise ValueError("FINRAG_RATE_LIMIT_* 必须为正整数")
        if self.max_context_chars < 1:
            raise ValueError("FINRAG_MAX_CONTEXT_CHARS 必须 ≥1")
        if self.audit_retention_days < AUDIT_RETENTION_MIN_DAYS:
            raise ValueError(
                "FINRAG_AUDIT_RETENTION_DAYS 不得低于 "
                f"{AUDIT_RETENTION_MIN_DAYS} 天（等保三级审计留存要求）"
            )
        if self.storage_backend not in _STORAGE_BACKENDS:
            raise ValueError(
                f"FINRAG_STORAGE_BACKEND 仅支持 local|minio，当前：{self.storage_backend}"
            )
        if self.store_backend not in _STORE_BACKENDS:
            raise ValueError(
                f"FINRAG_STORE_BACKEND 仅支持 sqlite|postgres，当前：{self.store_backend}"
            )
        if self.pg_pool_min < 1:
            raise ValueError("FINRAG_PG_POOL_MIN 必须 ≥1")
        if self.pg_pool_max < self.pg_pool_min:
            raise ValueError("FINRAG_PG_POOL_MAX 不得小于 FINRAG_PG_POOL_MIN")
        if self.store_backend == "postgres" and not self.pg_dsn:
            # fail-closed：postgres 后端必须有显式 DSN，绝不静默回退 sqlite。
            raise ValueError(
                "FINRAG_STORE_BACKEND=postgres 需要 FINRAG_PG_DSN"
                "（postgresql://user:pass@host:5432/db）"
            )
        if self.index_backend not in _INDEX_BACKENDS:
            raise ValueError(
                f"FINRAG_INDEX_BACKEND 仅支持 local|distributed，当前：{self.index_backend}"
            )
        if self.index_backend == "distributed":
            if self.store_backend != "postgres":
                # 分布式索引的 chunks 唯一事实源是 PG（doc_version 快照 +
                # replace_document_chunks 为 PgStore 扩展面），SQLite 无此语义。
                raise ValueError(
                    "FINRAG_INDEX_BACKEND=distributed 仅支持 "
                    "FINRAG_STORE_BACKEND=postgres（PG 唯一事实源）"
                )
            if not self.embedding_enable:
                raise ValueError(
                    "FINRAG_INDEX_BACKEND=distributed 需要 FINRAG_EMBEDDING_ENABLE=true"
                    "（向量一路由 Qdrant 承担，不提供无向量降级路径）"
                )
            if not self.qdrant_collection or not self.meili_index:
                raise ValueError(
                    "FINRAG_QDRANT_COLLECTION / FINRAG_MEILI_INDEX 不得为空"
                )
            for name, value in (
                ("FINRAG_QDRANT_URL", self.qdrant_url),
                ("FINRAG_MEILI_URL", self.meili_url),
            ):
                endpoint = urlparse(value)
                if (
                    endpoint.scheme not in {"http", "https"}
                    or not endpoint.netloc
                ):
                    raise ValueError(f"{name} 必须是 http(s):// 开头的完整地址，当前：{value}")
                if (
                    "@" in endpoint.netloc
                    or endpoint.username is not None
                    or endpoint.password is not None
                ):
                    # 端点内联凭据会进入错误回显；Meili key 走专用字段。
                    raise ValueError(f"{name} 不得包含用户名或密码")
            if min(
                self.qdrant_timeout,
                self.qdrant_admin_timeout,
                self.meili_timeout,
                self.meili_search_timeout,
            ) <= 0:
                raise ValueError(
                    "FINRAG_QDRANT_TIMEOUT / FINRAG_QDRANT_ADMIN_TIMEOUT / "
                    "FINRAG_MEILI_TIMEOUT / FINRAG_MEILI_SEARCH_TIMEOUT "
                    "必须为正数（秒）"
                )
        if self.queue_backend not in _QUEUE_BACKENDS:
            raise ValueError(
                f"FINRAG_QUEUE_BACKEND 仅支持 local|arq，当前：{self.queue_backend}"
            )
        if self.queue_backend == "arq":
            if self.store_backend != "postgres":
                # 多 API 进程并发接入的去重靠 PG 部分唯一索引（t2c0001）；
                # SQLite 单文件无跨进程约束语义。
                raise ValueError(
                    "FINRAG_QUEUE_BACKEND=arq 需要 FINRAG_STORE_BACKEND=postgres"
                    "（分布式队列要求 PG 唯一事实源）"
                )
            valkey = urlparse(self.valkey_url)
            if valkey.scheme not in {"redis", "rediss"} or not valkey.netloc:
                raise ValueError(
                    "FINRAG_VALKEY_URL 必须是 redis(s):// 开头的完整地址，"
                    f"当前：{self.valkey_url}"
                )
            if (
                "@" in valkey.netloc
                or valkey.username is not None
                or valkey.password is not None
            ):
                # 口令走 FINRAG_VALKEY_PASSWORD（repr=False），不进 URL/错误回显。
                raise ValueError(
                    "FINRAG_VALKEY_URL 不得包含用户名或口令；"
                    "口令请使用 FINRAG_VALKEY_PASSWORD"
                )
            if not self.ingest_queue:
                raise ValueError("FINRAG_INGEST_QUEUE 不得为空")
            if self.ingest_job_timeout <= 0:
                raise ValueError(
                    "FINRAG_INGEST_JOB_TIMEOUT 必须为正数（秒）"
                )
        if self.rerank_base_url:
            rerank = urlparse(self.rerank_base_url)
            if rerank.scheme not in {"http", "https"} or not rerank.netloc:
                raise ValueError(
                    "FINRAG_RERANK_BASE_URL 必须是 http(s):// 开头的完整地址，"
                    f"当前：{self.rerank_base_url}"
                )
            if (
                "@" in rerank.netloc
                or rerank.username is not None
                or rerank.password is not None
            ):
                # 与 T2b 端点校验同风格：内联凭据会进入错误回显。
                raise ValueError("FINRAG_RERANK_BASE_URL 不得包含用户名或密码")
        if self.max_upload_bytes <= 0 or self.max_request_bytes <= 0:
            raise ValueError("FINRAG_MAX_UPLOAD_BYTES 必须为正整数")
        if ".." in self.storage_prefix:
            raise ValueError("FINRAG_STORAGE_PREFIX 不得包含 ..")
        if self.storage_timeout <= 0:
            raise ValueError("FINRAG_STORAGE_TIMEOUT 必须为正数（秒）")
        if self.storage_max_retries < 0:
            raise ValueError("FINRAG_STORAGE_MAX_RETRIES 不得为负数")
        if self.ingest_sync_timeout <= 0:
            raise ValueError(
                "FINRAG_INGEST_SYNC_TIMEOUT 必须为正数（秒）"
            )
        if self.storage_endpoint:
            endpoint = urlparse(self.storage_endpoint)
            if (
                "@" in endpoint.netloc
                or endpoint.username is not None
                or endpoint.password is not None
            ):
                # 错误信息不得回显端点（其中可能含密码）。
                raise ValueError(
                    "FINRAG_STORAGE_ENDPOINT 不得包含用户名或密码；"
                    "MinIO 凭据请使用 FINRAG_STORAGE_ACCESS_KEY/FINRAG_STORAGE_SECRET_KEY"
                )
        if self.storage_backend == "minio":
            # 凭据不在此处强制：默认后端为 minio 时仍需允许仅凭 Settings() 启动，
            # 缺失凭据由 MinioStorage 构造时给出可操作报错。
            missing = [
                name
                for name, value in (
                    ("FINRAG_STORAGE_ENDPOINT", self.storage_endpoint),
                    ("FINRAG_STORAGE_BUCKET", self.storage_bucket),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    "MinIO 后端缺少必填配置：" + "、".join(missing)
                )
            parsed = urlparse(self.storage_endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(
                    "FINRAG_STORAGE_ENDPOINT 必须是 http(s):// 开头的完整地址，"
                    f"当前：{self.storage_endpoint}"
                )
        # 3a TOTP 密钥加密主密钥：设置即校验（合法 base64 且解码 32 字节）；
        # prod 缺失 fail-closed——迁移后库内全为密文，缺钥即不可用。
        if self.totp_enc_key:
            try:
                key_bytes = base64.b64decode(self.totp_enc_key, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError(
                    "FINRAG_TOTP_ENC_KEY 不是合法 base64：" f"{exc}"
                ) from exc
            if len(key_bytes) != 32:
                raise ValueError(
                    "FINRAG_TOTP_ENC_KEY 解码后必须为 32 字节"
                    "（生成：openssl rand -base64 32），"
                    f"当前 {len(key_bytes)} 字节"
                )
        elif self.env == "prod":
            raise ValueError(
                "FINRAG_ENV=prod 必须设置 FINRAG_TOTP_ENC_KEY"
                "（TOTP 密钥加密主密钥，openssl rand -base64 32；"
                "缺失则库内密文不可解，fail-closed）"
            )

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Settings:
        """从 FINRAG_ 环境变量构造；可选 env_file 作为低优先级来源。

        优先级：os.environ > env_file > 默认值。空字符串仍视为未设置。
        无参调用不会自动读取当前目录 .env（应用入口用 load_app_settings）。
        """
        file_values = _read_env_file(env_file) if env_file is not None else {}
        values: dict[str, object] = {}
        for f in fields(cls):
            env_name = _PREFIX + f.name.upper()
            raw = os.environ.get(env_name)
            if raw is None or raw == "":
                raw = file_values.get(f.name)
            if raw is None or raw == "":
                continue
            if f.name in _BOOL_FIELDS:
                values[f.name] = raw.strip().lower() in {"1", "true", "yes", "on"}
            elif f.name in _INT_FIELDS:
                values[f.name] = int(raw)
            elif f.name in _FLOAT_FIELDS:
                values[f.name] = float(raw)
            else:
                values[f.name] = raw
        return cls(**values)  # type: ignore[arg-type]


def load_app_settings() -> Settings:
    """应用入口加载配置：显式 FINRAG_ENV_FILE > 当前目录 .env > 纯环境变量。"""
    explicit = os.environ.get("FINRAG_ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ValueError(f"FINRAG_ENV_FILE 指定的文件不存在：{explicit}")
        return Settings.from_env(path)
    default = Path.cwd() / ".env"
    if default.is_file():
        return Settings.from_env(default)
    return Settings.from_env()
