"""配置：默认值与环境变量覆盖解析。"""
from __future__ import annotations

import base64
import os

import pytest

from finrag_saturn.config import Settings, load_app_settings

# 3a：测试用 TOTP 加密主密钥（32 字节 → base64；仅测试，非真实环境值）。
_TEST_TOTP_ENC_KEY = base64.b64encode(b"A" * 32).decode()


def test_defaults() -> None:
    s = Settings.from_env()
    assert s.top_k == 5
    assert s.rrf_k == 60
    assert s.embedding_enable is True
    assert s.rerank_enable is False
    assert s.auth_mode == "local"
    assert s.audit_retention_days == 180
    assert s.max_context_chars == 8000
    assert s.chunk_keep_table_whole is True
    assert s.monitoring_enable is True
    assert s.monitoring_log_format == "auto"
    assert s.monitoring_sample_rate == -1.0
    assert s.monitoring_slow_ms == 3000


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TOP_K", "7")
    monkeypatch.setenv("FINRAG_EMBEDDING_ENABLE", "false")
    monkeypatch.setenv("FINRAG_REFUSAL_MIN_SCORE", "0.35")
    monkeypatch.setenv("FINRAG_DISCLAIMER_TEXT", "测试声明")
    monkeypatch.setenv("FINRAG_MAX_CONTEXT_CHARS", "4000")
    monkeypatch.setenv("FINRAG_CHUNK_KEEP_TABLE_WHOLE", "false")
    monkeypatch.setenv("FINRAG_MONITORING_ENABLE", "false")
    monkeypatch.setenv("FINRAG_MONITORING_SLOW_MS", "1500")
    monkeypatch.setenv("FINRAG_MONITORING_SAMPLE_RATE", "0.25")
    s = Settings.from_env()
    assert s.top_k == 7
    assert s.embedding_enable is False
    assert s.refusal_min_score == 0.35
    assert s.disclaimer_text == "测试声明"
    assert s.max_context_chars == 4000
    assert s.chunk_keep_table_whole is False
    assert s.monitoring_enable is False
    assert s.monitoring_slow_ms == 1500
    assert s.monitoring_sample_rate == 0.25


def test_auth_defaults() -> None:
    s = Settings()
    assert s.auth_session_hours == 8
    assert s.auth_idle_minutes == 30
    assert s.auth_max_failures == 5
    assert s.auth_lock_minutes == 30
    assert s.password_rotation_days == 90
    assert s.trust_proxy is False
    assert s.admin_password == ""


def test_auth_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_AUTH_SESSION_HOURS", "4")
    monkeypatch.setenv("FINRAG_AUTH_IDLE_MINUTES", "15")
    monkeypatch.setenv("FINRAG_AUTH_MAX_FAILURES", "3")
    monkeypatch.setenv("FINRAG_AUTH_LOCK_MINUTES", "10")
    monkeypatch.setenv("FINRAG_PASSWORD_ROTATION_DAYS", "60")
    monkeypatch.setenv("FINRAG_TRUST_PROXY", "true")
    monkeypatch.setenv("FINRAG_ADMIN_PASSWORD", "Str0ng-Passw0rd!")
    s = Settings.from_env()
    assert s.auth_session_hours == 4
    assert s.auth_idle_minutes == 15
    assert s.auth_max_failures == 3
    assert s.auth_lock_minutes == 10
    assert s.password_rotation_days == 60
    assert s.trust_proxy is True
    assert s.admin_password == "Str0ng-Passw0rd!"


def test_unknown_env_value_rejected() -> None:
    # 未知值不得静默按 dev 处理（会开放 /docs、信任 X-FinRAG-User）。
    with pytest.raises(ValueError, match="FINRAG_ENV"):
        Settings(env="prd")
    with pytest.raises(ValueError, match="FINRAG_ENV"):
        Settings(env="staging")
    with pytest.raises(ValueError, match="FINRAG_ENV"):
        Settings(env="")


def test_unimplemented_auth_mode_fails_fast() -> None:
    with pytest.raises(ValueError, match="sso"):
        Settings(auth_mode="sso")
    with pytest.raises(ValueError, match="AUTH_MODE"):
        Settings(auth_mode="oidc")


def test_env_normalized_case_and_alias() -> None:
    # prod 分支是安全开关（fail-closed 身份、/docs 关闭），拼写差异不得退化。
    # 3a：prod 档要求 totp_enc_key（缺失即配置校验失败）。
    assert Settings(env="PROD", totp_enc_key=_TEST_TOTP_ENC_KEY).env == "prod"
    assert (
        Settings(env=" Production ", totp_enc_key=_TEST_TOTP_ENC_KEY).env == "prod"
    )
    assert Settings(env="DEV").env == "dev"
    assert Settings(env="development").env == "dev"
    assert Settings(env="prod", totp_enc_key=_TEST_TOTP_ENC_KEY).env == "prod"
    assert Settings().env == "dev"


# ---------------------------------------------------------------------------
# 3a：TOTP 加密主密钥校验（prod 必填 fail-closed；dev/test 可缺省）。
# ---------------------------------------------------------------------------
def test_prod_missing_totp_enc_key_fails() -> None:
    with pytest.raises(ValueError, match="FINRAG_TOTP_ENC_KEY"):
        Settings(env="prod")


def test_prod_invalid_totp_enc_key_fails() -> None:
    # 非 base64 / 解码后非 32 字节：给出可操作错误，值原文不回显。
    with pytest.raises(ValueError, match="base64"):
        Settings(env="prod", totp_enc_key="not!!base64!!!")
    with pytest.raises(ValueError, match="32 字节"):
        Settings(env="prod", totp_enc_key=base64.b64encode(b"short").decode())


def test_dev_default_allows_missing_totp_enc_key() -> None:
    # dev/test 缺省合法：落明文兼容路径（一次性警告由服务层负责）。
    assert Settings().totp_enc_key == ""
    assert Settings(env="dev", totp_enc_key=_TEST_TOTP_ENC_KEY).totp_enc_key != ""


def test_valid_totp_enc_key_accepted() -> None:
    s = Settings(env="prod", totp_enc_key=_TEST_TOTP_ENC_KEY)
    assert s.totp_enc_key == _TEST_TOTP_ENC_KEY
    # repr 绝不回显密钥。
    assert _TEST_TOTP_ENC_KEY not in repr(s)


def test_admin_password_not_in_repr() -> None:
    s = Settings(admin_password="Super-Secret-123!")
    assert "Super-Secret-123!" not in repr(s)


def test_storage_defaults() -> None:
    s = Settings()
    assert s.storage_backend == "minio"
    assert s.storage_endpoint == "http://127.0.0.1:9000"
    assert s.storage_local_root == ""
    assert s.storage_bucket == "finrag"
    assert s.storage_prefix == "finrag"
    assert s.max_upload_bytes == 52428800
    assert s.upload_temp_dir == ""
    assert s.storage_use_path_style is True
    assert s.storage_verify_tls is True
    assert s.storage_auto_create_bucket is True
    assert s.storage_delete_on_document_delete is False


def test_storage_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_STORAGE_BACKEND", "local")
    monkeypatch.setenv("FINRAG_STORAGE_LOCAL_ROOT", "D:/objects")
    monkeypatch.setenv("FINRAG_STORAGE_BUCKET", "reports")
    monkeypatch.setenv("FINRAG_STORAGE_PREFIX", "finrag/prod")
    monkeypatch.setenv("FINRAG_STORAGE_USE_PATH_STYLE", "0")
    monkeypatch.setenv("FINRAG_STORAGE_VERIFY_TLS", "no")
    monkeypatch.setenv("FINRAG_STORAGE_AUTO_CREATE_BUCKET", "off")
    monkeypatch.setenv("FINRAG_STORAGE_DELETE_ON_DOCUMENT_DELETE", "yes")
    monkeypatch.setenv("FINRAG_MAX_UPLOAD_BYTES", "1024")
    monkeypatch.setenv("FINRAG_UPLOAD_TEMP_DIR", "D:/tmp/uploads")
    s = Settings.from_env()
    assert s.storage_local_root == "D:/objects"
    assert s.storage_bucket == "reports"
    assert s.storage_prefix == "finrag/prod"
    assert s.storage_use_path_style is False
    assert s.storage_verify_tls is False
    assert s.storage_auto_create_bucket is False
    assert s.storage_delete_on_document_delete is True
    assert s.max_upload_bytes == 1024
    assert s.upload_temp_dir == "D:/tmp/uploads"


def test_empty_env_value_still_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TOP_K", "")
    assert Settings.from_env().top_k == 5


def test_env_file_low_priority_and_no_environ_writes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "\ufeff# 注释行\n"
        "\n"
        "FINRAG_TOP_K=9\n"
        "export FINRAG_CHAT_MODEL='from-file'\n"
        "FINRAG_STORAGE_BUCKET=file-bucket # 行内注释\n"
        'FINRAG_STORAGE_SECRET_KEY="s3cr3t"\n'
        "FINRAG_DISCLAIMER_TEXT=\"含空格 的声明\"\n"
        "OTHER_KEY=ignored\n",
        encoding="utf-8",
    )
    for name in (
        "FINRAG_TOP_K",
        "FINRAG_CHAT_MODEL",
        "FINRAG_STORAGE_BUCKET",
        "FINRAG_STORAGE_SECRET_KEY",
        "FINRAG_DISCLAIMER_TEXT",
        "OTHER_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FINRAG_TOP_K", "11")

    s = Settings.from_env(env_file)
    assert s.top_k == 11  # 真实环境变量优先
    assert s.chat_model == "from-file"
    assert s.storage_bucket == "file-bucket"
    assert s.storage_secret_key == "s3cr3t"
    assert s.disclaimer_text == "含空格 的声明"
    # .env 解析不得写入 os.environ。
    for name in (
        "FINRAG_CHAT_MODEL",
        "FINRAG_STORAGE_BUCKET",
        "FINRAG_STORAGE_SECRET_KEY",
        "FINRAG_DISCLAIMER_TEXT",
        "OTHER_KEY",
    ):
        assert os.environ.get(name) is None
    assert Settings.from_env().chat_model != "from-file"


def test_from_env_without_arg_ignores_cwd_dotenv(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("FINRAG_TOP_K=9\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FINRAG_TOP_K", raising=False)
    assert Settings.from_env().top_k == 5


def test_load_app_settings_reads_env_file_and_explicit_wins(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("FINRAG_TOP_K=8\nFINRAG_CHAT_MODEL=file-model\n", encoding="utf-8")
    monkeypatch.setenv("FINRAG_ENV_FILE", str(env_file))
    monkeypatch.delenv("FINRAG_TOP_K", raising=False)
    monkeypatch.delenv("FINRAG_CHAT_MODEL", raising=False)

    s = load_app_settings()
    assert s.top_k == 8 and s.chat_model == "file-model"

    monkeypatch.setenv("FINRAG_TOP_K", "4")
    assert load_app_settings().top_k == 4


def test_load_app_settings_reads_cwd_dotenv(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("FINRAG_RERANK_ENABLE=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FINRAG_ENV_FILE", raising=False)
    monkeypatch.delenv("FINRAG_RERANK_ENABLE", raising=False)
    assert load_app_settings().rerank_enable is True


def test_load_app_settings_explicit_missing_file(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FINRAG_ENV_FILE", str(tmp_path / "missing.env"))
    with pytest.raises(ValueError, match="不存在"):
        load_app_settings()


def test_storage_backend_validation() -> None:
    with pytest.raises(ValueError, match="local|minio"):
        Settings(storage_backend="s3")
    with pytest.raises(ValueError, match="必须为正整数"):
        Settings(max_upload_bytes=0)
    with pytest.raises(ValueError, match="不得包含"):
        Settings(storage_prefix="../evil")


def test_minio_backend_requires_endpoint_and_bucket() -> None:
    with pytest.raises(ValueError, match="FINRAG_STORAGE_ENDPOINT"):
        Settings(storage_backend="minio", storage_endpoint="")
    with pytest.raises(ValueError, match="http"):
        Settings(storage_backend="minio", storage_endpoint="127.0.0.1:9000")
    with pytest.raises(ValueError, match="FINRAG_STORAGE_BUCKET"):
        Settings(storage_backend="minio", storage_bucket="")
    ok = Settings(
        storage_backend="minio",
        storage_endpoint="https://minio.example.com:9000",
        storage_access_key="a",
        storage_secret_key="s",
    )
    assert ok.storage_backend == "minio"
    # 默认 minio 但凭据为空：配置层放行，由 MinioStorage 构造时明确报错。
    assert Settings().storage_access_key == ""


def test_storage_secrets_not_in_repr() -> None:
    s = Settings(storage_access_key="ACCESS-KEY-123", storage_secret_key="SECRET-KEY-456")
    text = repr(s)
    assert "ACCESS-KEY-123" not in text
    assert "SECRET-KEY-456" not in text


@pytest.mark.parametrize(
    "raw_value,expected",
    [
        ('"my bucket" # note', "my bucket"),
        ("'my bucket' # note", "my bucket"),
        ("my bucket # note", "my bucket"),
        ('"keep # inside" # note', "keep # inside"),
        ("plain#hash", "plain#hash"),
    ],
)
def test_env_file_quotes_and_inline_comments(
    tmp_path, monkeypatch: pytest.MonkeyPatch, raw_value: str, expected: str
) -> None:
    env_file = tmp_path / "quotes.env"
    env_file.write_text(f"FINRAG_STORAGE_BUCKET={raw_value}\n", encoding="utf-8")
    monkeypatch.delenv("FINRAG_STORAGE_BUCKET", raising=False)
    assert Settings.from_env(env_file).storage_bucket == expected


def test_storage_endpoint_rejects_userinfo_without_leaking_password() -> None:
    with pytest.raises(ValueError, match="不得包含用户名或密码") as exc_info:
        Settings(
            storage_backend="minio",
            storage_endpoint="http://svc:APISECRET123@minio.example.com:9000",
            storage_access_key="a",
            storage_secret_key="s",
        )
    assert "APISECRET123" not in str(exc_info.value)

    # local 后端同样拒绝，防止日后切换后端时凭据经 status/502 回显。
    with pytest.raises(ValueError, match="不得包含用户名或密码"):
        Settings(storage_endpoint="https://user:APISECRET123@example.com")


def test_ingest_sync_timeout_default_env_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FINRAG_INGEST_SYNC_TIMEOUT", raising=False)
    assert Settings.from_env().ingest_sync_timeout == 900.0

    monkeypatch.setenv("FINRAG_INGEST_SYNC_TIMEOUT", "0.25")
    assert Settings.from_env().ingest_sync_timeout == 0.25

    for invalid in ("0", "-1"):
        monkeypatch.setenv("FINRAG_INGEST_SYNC_TIMEOUT", invalid)
        with pytest.raises(ValueError, match="FINRAG_INGEST_SYNC_TIMEOUT"):
            Settings.from_env()
    with pytest.raises(ValueError, match="FINRAG_INGEST_SYNC_TIMEOUT"):
        Settings(ingest_sync_timeout=0)
    with pytest.raises(ValueError, match="FINRAG_INGEST_SYNC_TIMEOUT"):
        Settings(ingest_sync_timeout=-1)


def test_storage_timeout_and_retries_defaults_env_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = Settings()
    assert defaults.storage_timeout == 5.0
    assert defaults.storage_max_retries == 1

    monkeypatch.setenv("FINRAG_STORAGE_TIMEOUT", "2.5")
    monkeypatch.setenv("FINRAG_STORAGE_MAX_RETRIES", "4")
    s = Settings.from_env()
    assert s.storage_timeout == 2.5
    assert s.storage_max_retries == 4

    with pytest.raises(ValueError, match="FINRAG_STORAGE_TIMEOUT"):
        Settings(storage_timeout=0)
    with pytest.raises(ValueError, match="FINRAG_STORAGE_MAX_RETRIES"):
        Settings(storage_max_retries=-1)


@pytest.mark.parametrize(
    "kwargs,field",
    [
        ({"chunk_max_tokens": 63}, "FINRAG_CHUNK_MAX_TOKENS"),
        ({"chunk_table_max_tokens": 63}, "FINRAG_CHUNK_TABLE_MAX_TOKENS"),
        # 前缀开启：预算下限 103（前缀+包装）+ 64 = 167。
        ({"chunk_max_tokens": 160}, "FINRAG_CHUNK_MAX_TOKENS"),
        ({"chunk_table_max_tokens": 160}, "FINRAG_CHUNK_TABLE_MAX_TOKENS"),
        ({"chunk_max_tokens": 166}, "FINRAG_CHUNK_MAX_TOKENS"),
        ({"chunk_table_max_rows": 0}, "FINRAG_CHUNK_TABLE_MAX_ROWS"),
        ({"chunk_token_safety": 0.4}, "FINRAG_CHUNK_TOKEN_SAFETY"),
        ({"chunk_chars_per_token": 4.5}, "FINRAG_CHUNK_CHARS_PER_TOKEN"),
        ({"chunk_size": 100, "chunk_overlap": 51}, "FINRAG_CHUNK_OVERLAP"),
        ({"max_context_chars": 0}, "FINRAG_MAX_CONTEXT_CHARS"),
    ],
)
def test_chunk_settings_reject_invalid(kwargs: dict, field: str) -> None:
    with pytest.raises(ValueError, match=field):
        Settings(**kwargs)


def test_chunk_prefix_budget_error_mentions_fields_and_reserve() -> None:
    with pytest.raises(ValueError) as exc_info:
        Settings(chunk_max_tokens=160)
    message = str(exc_info.value)
    assert "FINRAG_CHUNK_MAX_TOKENS" in message
    assert "FINRAG_CHUNK_CHARS_PER_TOKEN" in message
    assert "167" in message
    assert "103" in message


@pytest.mark.parametrize(
    "kwargs",
    [
        # 前缀关闭时只需 64；160 是合法边界（复核报告 m-08 指定用例）。
        {"chunk_max_tokens": 160, "chunk_context_prefix_enable": False},
        # 前缀开启时 167 恰为下限（103 + 64）。
        {"chunk_max_tokens": 167},
        {"chunk_table_max_tokens": 167},
        {
            "chunk_max_tokens": 64,
            "chunk_table_max_tokens": 64,
            "chunk_context_prefix_enable": False,
        },
    ],
)
def test_chunk_settings_accept_valid_boundaries(kwargs: dict) -> None:
    s = Settings(**kwargs)
    assert s.chunk_max_tokens >= 64
    assert s.chunk_table_max_tokens >= 64
