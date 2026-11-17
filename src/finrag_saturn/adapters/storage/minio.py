"""MinIO/S3 存储适配器：boto3 延迟导入，可注入客户端供测试替身使用。

boto3/botocore 不在模块顶层导入（tests/test_imports.py 与未装 minio extra 的
部署都必须能导入本模块）；缺失时构造明确抛 ProviderError，绝不降级 local。
"""
from __future__ import annotations

import re
import shutil
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.core.ingest.formats import sanitize_filename

_CHUNK_SIZE = 1024 * 1024
_BUCKET_CACHE_TTL_SECONDS = 60.0
_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound", "NoSuchBucket"})
_BUCKET_OK_CODES = frozenset({"403", "AccessDenied"})
_BUCKET_EXISTS_CODES = frozenset({"BucketAlreadyOwnedByYou", "BucketAlreadyExists"})
_ENDPOINT_CREDENTIAL_RE = re.compile(r"(https?://)[^/\s@]+@", re.IGNORECASE)


def _redact_credentials(text: str) -> str:
    """错误消息中去除 URL userinfo，避免端点凭据经 502/status detail 回显。"""
    return _ENDPOINT_CREDENTIAL_RE.sub(r"\1", text)


def _error_code(exc: Exception) -> str:
    """从 botocore ClientError（或测试替身）提取错误码，避免顶层导入 botocore。"""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return ""
    error = response.get("Error")
    code = str(error.get("Code", "")) if isinstance(error, dict) else ""
    if not code:
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status == 404:
            return "404"
    return code


class MinioStorage:
    """S3 兼容对象存储；桶私有，键由服务端生成（含 prefix）。"""

    backend = "minio"

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        prefix: str = "finrag",
        use_path_style: bool = True,
        verify_tls: bool = True,
        auto_create_bucket: bool = True,
        timeout: float = 5.0,
        max_retries: int = 1,
        client: Any | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.bucket = bucket
        self.prefix = prefix
        self.auto_create_bucket = auto_create_bucket
        self._bucket_ready = False
        self._bucket_checked_at = 0.0
        if client is not None:
            self._client = client
            return
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise ProviderError(
                'MinIO 后端需要安装 boto3：pip install -e ".[minio]"'
            ) from exc
        if not access_key or not secret_key:
            raise ProviderError(
                "MinIO 后端缺少凭据：请设置 FINRAG_STORAGE_ACCESS_KEY 与 "
                "FINRAG_STORAGE_SECRET_KEY；或将 FINRAG_STORAGE_BACKEND 改为 local"
            )
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            verify=verify_tls,
            config=Config(
                s3={"addressing_style": "path" if use_path_style else "virtual"},
                retries={"max_attempts": max(1, max_retries)},
                connect_timeout=timeout,
                read_timeout=timeout,
            ),
        )

    # ---- 内部 ----

    def _mark_bucket_ready(self) -> None:
        self._bucket_ready = True
        self._bucket_checked_at = time.monotonic()

    def _ensure_bucket(self, *, force: bool = False) -> None:
        """检查/创建桶；默认缓存 60 秒，``force=True`` 强制真实探测（status 用）。"""
        if (
            not force
            and self._bucket_ready
            and time.monotonic() - self._bucket_checked_at < _BUCKET_CACHE_TTL_SECONDS
        ):
            return
        self._bucket_ready = False
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except Exception as exc:  # noqa: BLE001 - 显式分类包装
            code = _error_code(exc)
            if code in _BUCKET_OK_CODES:
                # 无权 HeadBucket 不代表对象不可读写：继续，由实际操作暴露。
                self._mark_bucket_ready()
                return
            if code not in _NOT_FOUND_CODES:
                raise ProviderError(
                    _redact_credentials(f"MinIO 桶检查失败：{self.bucket}（{exc}）")
                ) from exc
            if not self.auto_create_bucket:
                raise ProviderError(
                    f"存储桶不存在且未启用自动创建：{self.bucket}"
                ) from exc
            try:
                self._client.create_bucket(Bucket=self.bucket)
            except Exception as create_exc:  # noqa: BLE001
                if _error_code(create_exc) not in _BUCKET_EXISTS_CODES:
                    raise ProviderError(
                        _redact_credentials(
                            f"MinIO 自动建桶失败：{self.bucket}（{create_exc}）"
                        )
                    ) from create_exc
        self._mark_bucket_ready()

    def _wrap(self, action: str, exc: Exception) -> ProviderError:
        return ProviderError(
            _redact_credentials(f"MinIO {action}失败：{self.bucket}（{exc}）")
        )

    # ---- StorageProvider ----

    def put(self, key: str, data: BinaryIO, *, content_type: str = "") -> None:
        self._ensure_bucket()
        extra = {"ContentType": content_type or "application/octet-stream"}
        try:
            self._client.upload_fileobj(
                data, self.bucket, key, ExtraArgs=extra
            )
        except Exception as exc:  # noqa: BLE001
            # 上传失败可能意味着连接中断：清缓存，下次探测真实状态。
            self._bucket_ready = False
            raise self._wrap("上传", exc) from exc

    def open(self, key: str) -> BinaryIO:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except Exception as exc:  # noqa: BLE001
            if _error_code(exc) in _NOT_FOUND_CODES:
                raise NotFoundError(f"存储对象不存在：{key}") from exc
            raise self._wrap("读取", exc) from exc
        return response["Body"]

    @contextmanager
    def materialize(
        self,
        key: str,
        dest_dir: str | Path,
        *,
        filename: str | None = None,
    ) -> Iterator[Path]:
        target_dir = Path(dest_dir) / uuid.uuid4().hex
        target = target_dir / sanitize_filename(filename or Path(key).name)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            body = self.open(key)
            try:
                with open(target, "wb") as handle:
                    shutil.copyfileobj(body, handle, length=_CHUNK_SIZE)
            finally:
                close = getattr(body, "close", None)
                if close is not None:
                    close()
            yield target
        finally:
            shutil.rmtree(target_dir, ignore_errors=True)

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("删除", exc) from exc

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception as exc:  # noqa: BLE001
            if _error_code(exc) in _NOT_FOUND_CODES:
                return False
            raise self._wrap("存在性检查", exc) from exc

    def check_ready(self) -> None:
        # 状态端点必须反映实时可用性：绕过缓存强制 head_bucket。
        self._ensure_bucket(force=True)
