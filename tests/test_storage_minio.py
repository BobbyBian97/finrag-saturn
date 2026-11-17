"""MinioStorage：可注入客户端（FakeS3）单测 + moto 集成（未安装 moto 时跳过）。"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from finrag_saturn import bootstrap
from finrag_saturn.adapters.storage.minio import MinioStorage
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.core.protocols import StorageProvider
from finrag_saturn.services.files_service import FilesService

_SRC = Path(__file__).resolve().parents[1] / "src"


class FakeError(Exception):
    """模拟 botocore ClientError 的 response 结构，避免测试导入 botocore。"""

    def __init__(self, code: str = "", *, status: int | None = None) -> None:
        super().__init__(code or f"status {status}")
        response: dict[str, Any] = {}
        if code:
            response["Error"] = {"Code": code}
        if status is not None:
            response["ResponseMetadata"] = {"HTTPStatusCode": status}
        self.response = response


class FakeS3:
    """最小 S3 客户端替身：仅覆盖 MinioStorage 使用的方法。"""

    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.head_error: Exception | None = None
        self.create_error: Exception | None = None
        self.upload_error: Exception | None = None
        self.get_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.head_object_error: Exception = FakeError("404", status=404)

    def head_bucket(self, *, Bucket: str) -> None:
        self.calls.append(("head_bucket", Bucket))
        if self.head_error is not None:
            raise self.head_error
        if Bucket not in self.buckets:
            raise FakeError("404", status=404)

    def create_bucket(self, *, Bucket: str) -> None:
        self.calls.append(("create_bucket", Bucket))
        if self.create_error is not None:
            raise self.create_error
        self.buckets.add(Bucket)

    def upload_fileobj(self, data, bucket: str, key: str, ExtraArgs=None) -> None:
        self.calls.append(("upload_fileobj", bucket, key, ExtraArgs))
        if self.upload_error is not None:
            raise self.upload_error
        self.objects[(bucket, key)] = data.read()

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.get_error is not None:
            raise self.get_error
        if (Bucket, Key) not in self.objects:
            raise FakeError("NoSuchKey", status=404)
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.head_object_error is not None and (Bucket, Key) not in self.objects:
            raise self.head_object_error
        if (Bucket, Key) not in self.objects:
            raise FakeError("404", status=404)
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        if self.delete_error is not None:
            raise self.delete_error
        self.objects.pop((Bucket, Key), None)


def _storage(fake: FakeS3, **overrides) -> MinioStorage:
    options: dict[str, Any] = {
        "endpoint": "http://127.0.0.1:9000",
        "bucket": "finrag-test",
        "access_key": "test-access",
        "secret_key": "test-secret",
        "prefix": "finrag",
    }
    options.update(overrides)
    return MinioStorage(client=fake, **options)


def test_backend_and_protocol() -> None:
    storage = _storage(FakeS3())
    assert storage.backend == "minio"
    assert isinstance(storage, StorageProvider)


def test_put_open_exists_auto_create_bucket_once() -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.put("finrag/ab/one", io.BytesIO(b"hello"), content_type="text/plain")
    storage.put("finrag/ab/two", io.BytesIO(b"world"), content_type="")

    assert fake.objects[("finrag-test", "finrag/ab/one")] == b"hello"
    assert fake.objects[("finrag-test", "finrag/ab/two")] == b"world"
    extra_args = [call[3] for call in fake.calls if call[0] == "upload_fileobj"]
    assert extra_args[0] == {"ContentType": "text/plain"}
    assert extra_args[1] == {"ContentType": "application/octet-stream"}
    assert [call[0] for call in fake.calls].count("create_bucket") == 1
    assert storage.exists("finrag/ab/one") is True
    with storage.open("finrag/ab/one") as body:
        assert body.read() == b"hello"


def test_auto_create_disabled_raises() -> None:
    fake = FakeS3()
    storage = _storage(fake, auto_create_bucket=False)
    with pytest.raises(ProviderError, match="未启用自动创建"):
        storage.put("k", io.BytesIO(b"x"))
    assert all(call[0] != "create_bucket" for call in fake.calls)


def test_head_bucket_access_denied_continues() -> None:
    fake = FakeS3()
    fake.buckets.add("finrag-test")
    fake.head_error = FakeError("AccessDenied", status=403)
    storage = _storage(fake)
    storage.put("k", io.BytesIO(b"x"))
    assert fake.objects[("finrag-test", "k")] == b"x"
    assert fake.calls.count(("create_bucket", "finrag-test")) == 0


def test_head_bucket_unexpected_error_wrapped() -> None:
    fake = FakeS3()
    fake.head_error = FakeError("500", status=500)
    storage = _storage(fake)
    with pytest.raises(ProviderError, match="桶检查失败"):
        storage.check_ready()


def test_create_bucket_already_owned_tolerated() -> None:
    fake = FakeS3()
    fake.create_error = FakeError("BucketAlreadyOwnedByYou", status=409)
    storage = _storage(fake)
    storage.check_ready()
    assert fake.calls.count(("create_bucket", "finrag-test")) == 1


def test_open_missing_raises_not_found() -> None:
    storage = _storage(FakeS3())
    with pytest.raises(NotFoundError):
        storage.open("missing")
    assert storage.exists("missing") is False


def test_exists_status_only_404_is_false() -> None:
    fake = FakeS3()
    fake.head_object_error = FakeError(status=404)
    storage = _storage(fake)
    assert storage.exists("missing") is False


def test_open_and_exists_unexpected_errors_wrapped() -> None:
    fake = FakeS3()
    fake.get_error = FakeError("500", status=500)
    storage = _storage(fake)
    with pytest.raises(ProviderError, match="读取失败"):
        storage.open("k")

    fake = FakeS3()
    fake.head_object_error = FakeError("500", status=500)
    storage = _storage(fake)
    with pytest.raises(ProviderError, match="存在性检查失败"):
        storage.exists("k")


def test_put_and_delete_errors_wrapped() -> None:
    fake = FakeS3()
    fake.upload_error = FakeError("SlowDown", status=503)
    storage = _storage(fake)
    with pytest.raises(ProviderError, match="上传失败"):
        storage.put("k", io.BytesIO(b"x"))

    fake = FakeS3()
    fake.delete_error = FakeError("500", status=500)
    storage = _storage(fake)
    with pytest.raises(ProviderError, match="删除失败"):
        storage.delete("k")


def test_materialize_downloads_to_uuid_dir_and_cleans(tmp_path) -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.put("finrag/cd/report", io.BytesIO(b"payload"))

    with storage.materialize(
        "finrag/cd/report", tmp_path / "downloads", filename="../../报告.txt"
    ) as path:
        assert path.name == "报告.txt"
        assert path.read_bytes() == b"payload"
        target_dir = path.parent
        assert target_dir.parent == tmp_path / "downloads"

    assert not target_dir.exists()
    assert list((tmp_path / "downloads").iterdir()) == []


def test_materialize_missing_key_cleans_dir(tmp_path) -> None:
    storage = _storage(FakeS3())
    with pytest.raises(NotFoundError):
        with storage.materialize("missing", tmp_path / "downloads"):
            pass
    downloads = tmp_path / "downloads"
    assert not downloads.exists() or list(downloads.iterdir()) == []


def test_check_ready_ensures_bucket_only_once() -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.check_ready()
    storage.check_ready()
    assert fake.calls.count(("create_bucket", "finrag-test")) == 1


def test_module_import_and_constructor_do_not_require_boto3() -> None:
    """边界 1：顶层不导入 boto3/botocore；缺少依赖时构造即 ProviderError。"""
    code = """
import sys

class _BlockOptional:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"boto3", "botocore"}:
            raise ImportError("blocked optional dependency: " + fullname)
        return None

sys.meta_path.insert(0, _BlockOptional())
from finrag_saturn.adapters.storage.minio import MinioStorage
from finrag_saturn.core.exceptions import ProviderError

try:
    MinioStorage(
        endpoint="http://127.0.0.1:9000",
        bucket="b",
        access_key="a",
        secret_key="s",
    )
except ProviderError as exc:
    assert "boto3" in str(exc)
    print("ok")
else:
    raise SystemExit("constructor should fail without boto3")
"""
    env = {**os.environ, "PYTHONPATH": str(_SRC)}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_moto_roundtrip_and_materialize(tmp_path) -> None:
    pytest.importorskip("moto")
    from moto import mock_aws

    with mock_aws():
        # moto 仅拦截标准 AWS 端点；自定义 endpoint 行为由 FakeS3 单测覆盖。
        storage = MinioStorage(
            endpoint="https://s3.amazonaws.com",
            bucket="finrag-moto",
            access_key="test-access",
            secret_key="test-secret",
            region="us-east-1",
            prefix="finrag",
        )
        storage.put("finrag/ab/one", io.BytesIO(b"moto-payload"), content_type="text/plain")
        assert storage.exists("finrag/ab/one") is True
        with storage.open("finrag/ab/one") as body:
            assert body.read() == b"moto-payload"

        with storage.materialize(
            "finrag/ab/one", tmp_path / "dl", filename="report.txt"
        ) as path:
            target_dir = path.parent
            assert path.name == "report.txt" and path.read_bytes() == b"moto-payload"
        assert not target_dir.exists()

        storage.delete("finrag/ab/one")
        assert storage.exists("finrag/ab/one") is False
        assert isinstance(storage, StorageProvider)


def test_moto_auto_create_disabled_raises() -> None:
    pytest.importorskip("moto")
    from moto import mock_aws

    with mock_aws():
        storage = MinioStorage(
            endpoint="https://s3.amazonaws.com",
            bucket="finrag-missing",
            access_key="test-access",
            secret_key="test-secret",
            auto_create_bucket=False,
        )
        with pytest.raises(ProviderError):
            storage.check_ready()


# ---- 状态缓存失效 / 超时重试配置 ----


def test_check_ready_bypasses_cache_and_recovers() -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.check_ready()
    assert fake.calls.count(("head_bucket", "finrag-test")) == 1

    fake.head_error = FakeError("500", status=500)
    with pytest.raises(ProviderError, match="桶检查失败"):
        storage.check_ready()

    fake.head_error = None
    storage.check_ready()
    assert fake.calls.count(("head_bucket", "finrag-test")) == 3


def test_status_reflects_minio_disconnect_and_recovery(tmp_path) -> None:
    fake = FakeS3()
    storage = _storage(fake)
    store = SqliteStore(str(tmp_path / "finrag.db"))
    try:
        service = FilesService(
            store=store,
            storage=storage,
            settings=Settings(data_dir=str(tmp_path / "data")),
            temp_dir=tmp_path / "tmp",
        )
        assert service.status()["available"] is True
        assert service.status()["backend"] == "minio"

        fake.head_error = FakeError("500", status=500)
        status = service.status()
        assert status["available"] is False
        assert status["detail"]

        fake.head_error = None
        assert service.status()["available"] is True
    finally:
        store.close()


def test_upload_cache_ttl_and_invalidation() -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.put("finrag/ab/a", io.BytesIO(b"a"))
    heads = fake.calls.count(("head_bucket", "finrag-test"))

    # TTL 内复用缓存，不重新 head_bucket。
    fake.head_error = FakeError("500", status=500)
    storage.put("finrag/ab/b", io.BytesIO(b"b"))
    assert fake.calls.count(("head_bucket", "finrag-test")) == heads

    # 模拟 TTL 过期：重新探测失败并清空缓存。
    storage._bucket_checked_at -= 61
    with pytest.raises(ProviderError, match="桶检查失败"):
        storage.put("finrag/ab/c", io.BytesIO(b"c"))
    assert storage._bucket_ready is False

    # 恢复后重新探测成功并可继续上传。
    fake.head_error = None
    storage.put("finrag/ab/d", io.BytesIO(b"d"))
    assert fake.objects[("finrag-test", "finrag/ab/d")] == b"d"


def test_upload_error_invalidates_bucket_cache() -> None:
    fake = FakeS3()
    storage = _storage(fake)
    storage.check_ready()
    fake.upload_error = FakeError("SlowDown", status=503)
    with pytest.raises(ProviderError, match="上传失败"):
        storage.put("finrag/ab/x", io.BytesIO(b"x"))
    assert storage._bucket_ready is False


def test_error_messages_redact_endpoint_credentials() -> None:
    class CredentialError(Exception):
        pass

    fake = FakeS3()
    fake.head_error = CredentialError(
        "Could not connect to http://svc:APISECRET123@127.0.0.1:9000"
    )
    storage = _storage(fake)
    with pytest.raises(ProviderError) as exc_info:
        storage.check_ready()
    message = str(exc_info.value)
    assert "APISECRET123" not in message
    assert "127.0.0.1:9000" in message


def test_constructor_uses_storage_timeout_and_retries(monkeypatch) -> None:
    boto3 = pytest.importorskip("boto3")
    captured: dict[str, Any] = {}

    def fake_client(*args, **kwargs):
        captured.update(kwargs)
        return FakeS3()

    monkeypatch.setattr(boto3, "client", fake_client)
    MinioStorage(
        endpoint="http://127.0.0.1:9000",
        bucket="finrag-test",
        access_key="test-access",
        secret_key="test-secret",
        timeout=2.5,
        max_retries=4,
    )
    config = captured["config"]
    assert config.connect_timeout == 2.5
    assert config.read_timeout == 2.5
    assert config.retries["max_attempts"] == 4


def test_constructor_requires_credentials() -> None:
    pytest.importorskip("boto3")
    with pytest.raises(ProviderError, match="FINRAG_STORAGE_ACCESS_KEY"):
        MinioStorage(
            endpoint="http://127.0.0.1:9000",
            bucket="finrag-test",
            access_key="",
            secret_key="",
        )


def test_bootstrap_uses_dedicated_storage_timeout_and_retries(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def fake_minio(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(bootstrap, "MinioStorage", fake_minio)
    settings = Settings(
        storage_backend="minio",
        storage_endpoint="http://127.0.0.1:9000",
        storage_access_key="a",
        storage_secret_key="s",
        storage_timeout=1.5,
        storage_max_retries=2,
    )
    bootstrap._build_storage(settings)
    assert captured["timeout"] == 1.5
    assert captured["max_retries"] == 2
