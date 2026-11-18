"""文件存储中间层：FilesService 单测与 /files、/storage/status、file_id 接入 API。"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.services.files_service import FilesService
from finrag_saturn.types import Document, StoredFile, User

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"
_PAYLOAD = _TEXT.encode("utf-8")
_SHA = hashlib.sha256(_PAYLOAD).hexdigest()


class FakeChat:
    def __init__(self) -> None:
        self.reply = "营业收入为12.5亿元[1]。"

    def chat(self, messages, *, stream: bool = False):
        return self.reply


class UnavailableStorage:
    """check_ready 必失败的存储替身：状态端点必须降级而非 500。"""

    backend = "local"

    def check_ready(self) -> None:
        raise ProviderError("对象存储不可达")

    def put(self, key, data, *, content_type=""):  # pragma: no cover - 未使用
        raise NotImplementedError

    def open(self, key):  # pragma: no cover - 未使用
        raise NotImplementedError

    def materialize(self, key, dest_dir, *, filename=None):  # pragma: no cover
        raise NotImplementedError

    def delete(self, key) -> None:  # pragma: no cover - 未使用
        raise NotImplementedError

    def exists(self, key) -> bool:  # pragma: no cover - 未使用
        raise NotImplementedError


def _login(client: TestClient, username: str) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


@contextmanager
def _api(tmp_path, *, gate_max_upload_bytes: int | None = None, **overrides):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        storage_local_root=str(tmp_path / "objects"),
        upload_temp_dir=str(tmp_path / "tmp"),
        **overrides,
    )
    container = build_container(settings, chat=FakeChat(), embedder=None)
    container.store.save_user(User(id="auditor", username="auditor", role="auditor"))
    container.store.set_password("admin", hash_password(PASSWORD))
    container.store.set_password("auditor", hash_password(PASSWORD))
    app = (
        create_app(max_upload_bytes=gate_max_upload_bytes)
        if gate_max_upload_bytes is not None
        else create_app()
    )
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        tokens = {
            "admin": {"Authorization": f"Bearer {_login(client, 'admin')}"},
            "auditor": {"Authorization": f"Bearer {_login(client, 'auditor')}"},
        }
        try:
            yield client, container, tokens
        finally:
            container.store.close()


@pytest.fixture()
def api(tmp_path):
    with _api(tmp_path) as context:
        yield context


def _admin(tokens):
    return tokens["admin"]


def _upload(
    client: TestClient,
    tokens,
    *,
    filename: str = "三季报.txt",
    data: bytes = _PAYLOAD,
    content_type: str = "text/plain",
    headers=None,
):
    return client.post(
        "/api/v1/files",
        files={"file": (filename, data, content_type)},
        headers=_admin(tokens) if headers is None else headers,
    )


def _temp_leftovers(temp_dir: Path) -> list[str]:
    if not temp_dir.exists():
        return []
    return [str(path) for path in temp_dir.iterdir()]


def test_upload_success_dedupe_and_audit(api) -> None:
    client, container, tokens = api
    first = _upload(client, tokens)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["sha256"] == _SHA
    assert body["size_bytes"] == len(_PAYLOAD)
    assert body["original_name"] == "三季报.txt"
    assert body["content_type"] == "text/plain"
    assert body["storage_backend"] == "local"
    assert body["deduplicated"] is False
    assert body["created_at"]
    assert len(body["file_id"]) == 32

    record = container.store.get_file(body["file_id"])
    assert record is not None
    assert record.storage_key == f"finrag/{_SHA[:2]}/{_SHA}"
    with container.storage.open(record.storage_key) as handle:
        assert handle.read() == _PAYLOAD

    second = _upload(client, tokens, filename="改名副本.txt")
    assert second.status_code == 200
    assert second.json()["file_id"] == body["file_id"]
    assert second.json()["deduplicated"] is True
    assert second.json()["original_name"] == "三季报.txt"  # 复用首条记录
    assert container.store.get_file_by_sha(_SHA, "local").id == body["file_id"]

    events = container.store.query(action="FILE_UPLOAD")
    assert len(events) == 2
    latest = events[0]
    assert latest.user_id == "admin"
    assert latest.detail["file_id"] == body["file_id"]
    assert latest.detail["sha256"] == _SHA
    assert latest.detail["size_bytes"] == len(_PAYLOAD)
    assert latest.detail["storage_backend"] == "local"
    assert latest.detail["deduplicated"] is True
    assert _temp_leftovers(container.files.temp_dir) == []


def test_upload_requires_sysadmin(api) -> None:
    client, container, tokens = api
    # T0-4 起 login 下发 finrag_session Cookie 且 deps 会兜底解析；
    # 本用例验证「未认证」，先清空测试客户端 Cookie 罐以免继承登录会话。
    client.cookies.jar.clear()
    assert _upload(client, tokens, headers={}).status_code == 401

    denied = _upload(client, tokens, headers=tokens["auditor"])
    assert denied.status_code == 403
    events = container.store.query(action="AUTH_DENY")
    assert events and events[0].detail["attempted_action"] == "FILE_UPLOAD"
    assert container.store.get_file_by_sha(_SHA, "local") is None


def test_upload_rejects_bad_format_and_empty(api) -> None:
    client, container, tokens = api
    bad = _upload(client, tokens, filename="tool.exe", data=b"MZ")
    assert bad.status_code == 400
    assert bad.json()["code"] == "UnsupportedFormatError"

    empty = _upload(client, tokens, filename="空.txt", data=b"")
    assert empty.status_code == 400
    assert empty.json()["code"] == "ValidationError"

    assert container.store.get_file_by_sha(_SHA, "local") is None
    assert _temp_leftovers(container.files.temp_dir) == []


def test_upload_sanitizes_filename(api) -> None:
    client, container, tokens = api
    response = _upload(
        client,
        tokens,
        filename="../../evil/报告 final.txt",
        data="清洗文件名".encode(),
    )
    assert response.status_code == 200, response.text
    assert response.json()["original_name"] == "报告 final.txt"


def test_upload_too_large_returns_413(tmp_path) -> None:
    with _api(tmp_path, max_upload_bytes=8) as (client, container, tokens):
        response = _upload(client, tokens, data=b"0123456789")
        assert response.status_code == 413
        assert response.json()["code"] == "FileTooLargeError"
        # 超限时既不留存储记录，也不留暂存文件。
        assert container.store.get_file_by_sha(_SHA, "local") is None
        assert container.store._query("SELECT * FROM files") == []
        assert _temp_leftovers(container.files.temp_dir) == []


def test_upload_self_heals_missing_object(api) -> None:
    client, container, tokens = api
    body = _upload(client, tokens).json()
    record = container.store.get_file(body["file_id"])
    assert record is not None
    Path(container.settings.storage_local_root, record.storage_key).unlink()
    assert container.storage.exists(record.storage_key) is False

    again = _upload(client, tokens, filename="再传.txt")
    assert again.status_code == 200
    assert again.json()["file_id"] == body["file_id"]
    assert again.json()["deduplicated"] is True
    assert container.storage.exists(record.storage_key) is True


def test_upload_concurrent_fallback_reuses_winner(api) -> None:
    """唯一约束兜底：落盘后 save_file 竞争失败时复用已落库记录。"""
    client, container, tokens = api
    body = _upload(client, tokens).json()
    existing = container.store.get_file(body["file_id"])
    candidate = StoredFile(
        id="loser",
        sha256=_SHA,
        storage_backend="local",
        storage_key=existing.storage_key,
        original_name="loser.txt",
        size_bytes=len(_PAYLOAD),
        created_by="admin",
    )
    assert container.store.save_file(candidate) is False
    assert container.store.get_file_by_sha(_SHA, "local").id == body["file_id"]


def test_document_from_file_id_flow(api) -> None:
    client, container, tokens = api
    upload = _upload(client, tokens).json()
    response = client.post(
        "/api/v1/documents",
        json={
            "file_id": upload["file_id"],
            "corpus_id": "research",
            "data_level": "internal",
            "format": "csv",  # 文件方式忽略客户端 format，由 original_name 决定
        },
        headers=_admin(tokens),
    )
    assert response.status_code == 200, response.text
    doc = response.json()
    assert doc["source_uri"] == f"upload://{upload['file_id']}"
    assert doc["format"] == "txt"
    assert doc["title"] == "三季报"
    assert doc["file_id"] == upload["file_id"]
    assert doc["sha256"] == _SHA
    assert doc["parse_status"] == "indexed"
    assert doc["version"] == 1

    listed = client.get("/api/v1/documents", headers=_admin(tokens)).json()
    assert [item["id"] for item in listed] == [doc["id"]]
    assert listed[0]["file_id"] == upload["file_id"]

    events = container.store.query(action="DOC_UPLOAD")
    assert events[0].detail["file_id"] == upload["file_id"]
    assert events[0].detail["sha256"] == _SHA

    # 同语料重入同一文件：同文档版本递增。
    again = client.post(
        "/api/v1/documents",
        json={"file_id": upload["file_id"], "corpus_id": "research", "title": "自定义标题"},
        headers=_admin(tokens),
    )
    assert again.status_code == 200
    assert again.json()["id"] == doc["id"]
    assert again.json()["version"] == 2
    assert again.json()["title"] == "自定义标题"

    # 不同语料：新文档。
    other = client.post(
        "/api/v1/documents",
        json={"file_id": upload["file_id"], "corpus_id": "deal"},
        headers=_admin(tokens),
    )
    assert other.status_code == 200
    assert other.json()["id"] != doc["id"]
    assert other.json()["version"] == 1


def test_document_source_xor_and_missing_file(api) -> None:
    client, container, tokens = api
    upload = _upload(client, tokens).json()
    both = client.post(
        "/api/v1/documents",
        json={
            "source_uri": "x.txt",
            "file_id": upload["file_id"],
            "corpus_id": "research",
        },
        headers=_admin(tokens),
    )
    assert both.status_code == 422

    neither = client.post(
        "/api/v1/documents",
        json={"corpus_id": "research"},
        headers=_admin(tokens),
    )
    assert neither.status_code == 422

    missing = client.post(
        "/api/v1/documents",
        json={"file_id": "not-exist", "corpus_id": "research"},
        headers=_admin(tokens),
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "NotFoundError"


def test_document_file_backend_mismatch_returns_502(api) -> None:
    client, container, tokens = api
    container.store.save_file(
        StoredFile(
            id="minio-file",
            sha256="f" * 64,
            storage_backend="minio",
            storage_key="finrag/ff/" + "f" * 64,
            original_name="旧对象.txt",
        )
    )
    response = client.post(
        "/api/v1/documents",
        json={"file_id": "minio-file", "corpus_id": "research"},
        headers=_admin(tokens),
    )
    assert response.status_code == 502
    assert response.json()["code"] == "ProviderError"


def test_storage_status_endpoint(api) -> None:
    client, _, tokens = api
    response = client.get("/api/v1/storage/status", headers=_admin(tokens))
    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "local"
    assert body["available"] is True
    assert body["detail"] == ""
    assert body["bucket"] == "finrag"
    assert body["prefix"] == "finrag"
    assert body["max_upload_bytes"] == 52428800

    assert (
        client.get("/api/v1/storage/status", headers=tokens["auditor"]).status_code
        == 403
    )
    # 未认证断言前清 Cookie 罐：避免继承本用例开头的 admin 登录会话。
    client.cookies.jar.clear()
    assert client.get("/api/v1/storage/status").status_code == 401


def test_storage_status_degrades_when_unavailable(tmp_path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
    )
    store = SqliteStore(settings.db_path)
    try:
        service = FilesService(
            store=store,
            storage=UnavailableStorage(),  # type: ignore[arg-type]
            settings=settings,
            temp_dir=tmp_path / "tmp",
        )
        status = service.status()
        assert status["available"] is False
        assert "不可达" in status["detail"]
        assert status["backend"] == "local"
    finally:
        store.close()


def test_delete_document_releases_orphan_file(tmp_path) -> None:
    with _api(tmp_path, storage_delete_on_document_delete=True) as (
        client,
        container,
        tokens,
    ):
        upload = _upload(client, tokens).json()
        doc = client.post(
            "/api/v1/documents",
            json={"file_id": upload["file_id"], "corpus_id": "research"},
            headers=_admin(tokens),
        ).json()
        record = container.store.get_file(upload["file_id"])
        assert record is not None and container.storage.exists(record.storage_key)

        deleted = client.delete(f"/api/v1/documents/{doc['id']}", headers=_admin(tokens))
        assert deleted.status_code == 200
        assert container.store.get_file(upload["file_id"]) is None
        assert container.storage.exists(record.storage_key) is False
        event = container.store.query(action="DOC_DELETE")[0]
        assert event.detail["file_id"] == upload["file_id"]
        assert event.detail["file_deleted"] is True


def test_delete_document_retains_file_by_default(api) -> None:
    client, container, tokens = api
    upload = _upload(client, tokens).json()
    doc = client.post(
        "/api/v1/documents",
        json={"file_id": upload["file_id"], "corpus_id": "research"},
        headers=_admin(tokens),
    ).json()
    record = container.store.get_file(upload["file_id"])
    assert record is not None

    client.delete(f"/api/v1/documents/{doc['id']}", headers=_admin(tokens))
    assert container.store.get_file(upload["file_id"]) is not None
    assert container.storage.exists(record.storage_key) is True
    event = container.store.query(action="DOC_DELETE")[0]
    assert event.detail["file_deleted"] is False


def test_release_orphan_guards(tmp_path) -> None:
    with _api(tmp_path, storage_delete_on_document_delete=True) as (_, container, _):
        orphan = container.files.upload(
            filename="orphan.txt",
            content_type="text/plain",
            data=io.BytesIO(b"orphan"),
            created_by="admin",
        )
        reference = container.files.upload(
            filename="ref.txt",
            content_type="text/plain",
            data=io.BytesIO(b"ref"),
            created_by="admin",
        )
        container.store.save_document(
            Document(
                id="d-ref",
                corpus_id="research",
                title="引用",
                source_uri=f"upload://{reference.record.id}",
                format="txt",
                file_id=reference.record.id,
                sha256=reference.record.sha256,
            )
        )
        # 仍被文档引用：保留。
        assert container.files.release_if_orphan(reference.record.id) is False
        assert container.store.get_file(reference.record.id) is not None
        # 无引用：按配置释放对象与记录。
        assert container.files.release_if_orphan(orphan.record.id) is True
        assert container.store.get_file(orphan.record.id) is None
        assert container.storage.exists(orphan.record.storage_key) is False

        # 后端不一致：跳过并保留，不误删其他后端对象。
        container.store.save_file(
            StoredFile(
                id="minio-orphan",
                sha256="e" * 64,
                storage_backend="minio",
                storage_key="finrag/ee/" + "e" * 64,
                original_name="旧.txt",
            )
        )
        assert container.files.release_if_orphan("minio-orphan") is False
        assert container.store.get_file("minio-orphan") is not None


# ---- 超大 Content-Length 前置拒绝（不进入 multipart 解析 / spool）----


def test_content_length_gate_rejects_before_body_parse() -> None:
    """中间件在 body 解析前返回 413：receive 从未被调用，不会产生暂存文件。"""
    app = create_app(max_upload_bytes=10)

    async def scenario():
        sent: list[dict] = []
        body_read = False

        async def receive():
            nonlocal body_read
            body_read = True
            return {
                "type": "http.request",
                "body": b"x" * 100,
                "more_body": False,
            }

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/files",
            "raw_path": b"/api/v1/files",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"content-length", b"100"),
                (b"content-type", b"multipart/form-data; boundary=x"),
            ],
            "client": ("testclient", 123),
            "server": ("testserver", 80),
        }
        await app(scope, receive, send)
        return sent, body_read

    messages, body_read = asyncio.run(scenario())
    start = next(item for item in messages if item["type"] == "http.response.start")
    body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    payload = json.loads(body)
    assert start["status"] == 413
    assert payload["code"] == "FileTooLargeError"
    assert payload["message"].startswith("上传文件超过大小上限")
    assert payload["detail"] == ""
    assert body_read is False


def test_content_length_gate_rejects_huge_header(tmp_path) -> None:
    with _api(
        tmp_path, gate_max_upload_bytes=8, max_upload_bytes=52428800
    ) as (client, container, tokens):
        response = client.post(
            "/api/v1/files",
            files={"file": ("小.txt", b"tiny", "text/plain")},
            headers={**_admin(tokens), "Content-Length": "999999"},
        )
        assert response.status_code == 413
        assert response.json()["code"] == "FileTooLargeError"
        assert container.store._query("SELECT * FROM files") == []
        assert _temp_leftovers(container.files.temp_dir) == []


def test_content_length_gate_allows_normal_small_upload(tmp_path) -> None:
    with _api(tmp_path, gate_max_upload_bytes=52428800) as (client, _, tokens):
        response = _upload(client, tokens, data=b"small")
        assert response.status_code == 200, response.text
        assert response.json()["size_bytes"] == 5


# ---- 上传失败 WARNING 日志 ----


class _FailingPutStorage(LocalStorage):
    def put(self, key, data, *, content_type=""):  # type: ignore[override]
        raise ProviderError("模拟写入失败")


def test_upload_failure_logs_warning_without_secrets(tmp_path, caplog) -> None:
    store = SqliteStore(str(tmp_path / "finrag.db"))
    try:
        service = FilesService(
            store=store,
            storage=_FailingPutStorage(tmp_path / "objects"),
            settings=Settings(data_dir=str(tmp_path / "data")),
            temp_dir=tmp_path / "tmp",
        )
        with caplog.at_level(
            logging.WARNING, logger="finrag_saturn.services.files_service"
        ):
            with pytest.raises(ProviderError):
                service.upload(
                    filename="C:\\secret\\失败 报告.txt",
                    content_type="text/plain",
                    data=io.BytesIO(b"abc"),
                    created_by="admin",
                )
        text = caplog.text
        assert "失败 报告.txt" in text  # 清洗后的文件名（无路径）
        assert "C:\\secret" not in text
        assert "size=3" in text
        assert "ProviderError" in text
        assert "模拟写入失败" in text
        assert "abc" not in text  # 不记录文件内容
        assert _temp_leftovers(service.temp_dir) == []
    finally:
        store.close()
