"""SSE 流式端点与客户端（T0-5）：帧格式、超时口径、非流式回退。

不依赖 Ollama：FakeChat 以生成器 yield 分片；SSE 用 TestClient 流式读取。
"""
from __future__ import annotations

import contextlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from finrag_saturn.adapters.openai_compat.chat import OpenAICompatChatProvider
from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.exceptions import ProviderError
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.types import ChatMessage, DataLevel, PermissionGrant, User
from finrag_saturn.ui import stream_client
from finrag_saturn.ui.stream_client import _parse_frame, _sse_events, stream_ask

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"


class PieceChat:
    """stream=True 时按分片 yield；stream=False 返回全文。"""

    def __init__(self, pieces: list[str] | None = None) -> None:
        self.pieces = pieces or ["营业收入为12.5亿元[1]。"]

    def chat(self, messages, *, stream: bool = False):
        if not stream:
            return "".join(self.pieces)
        return self._stream()

    def _stream(self):
        yield from self.pieces


class ExplodingChat(PieceChat):
    def _stream(self):
        raise ProviderError("Chat 流式调用失败：read timeout")
        yield ""  # pragma: no cover


def _sse_frames(text: str) -> list[tuple[str, dict]]:
    frames = [
        _parse_frame(frame) for frame in text.split("\n\n") if frame.strip()
    ]
    return [f for f in frames if f is not None]


@pytest.fixture()
def stream_api(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
    )
    container = build_container(settings, chat=PieceChat(), embedder=None)
    container.store.save_user(User(id="admin", username="admin", role="sysadmin"))
    container.store.set_password("admin", hash_password(PASSWORD))
    # 问答端账号（analyst）：与三员互斥；public+internal 授权覆盖接入分级。
    container.store.save_user(User(id="qa1", username="qa1", role="analyst"))
    container.store.set_password("qa1", hash_password(PASSWORD))
    for level in (DataLevel.PUBLIC, DataLevel.INTERNAL):
        container.store.save_grant(
            PermissionGrant(
                subject="analyst",
                subject_type="role",
                corpus_id="*",
                data_level=level,
            )
        )
    # 授权器快照在 build_container 时读取；测试补授权后同步刷新。
    container.authorizer.grants = container.store.list_grants()
    app = create_app(max_upload_bytes=1024 * 1024)
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        admin_login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}
        )
        qa_login = client.post(
            "/api/v1/auth/login",
            json={"username": "qa1", "password": PASSWORD, "client": "qa"},
        )
        headers = {
            "admin": {"Authorization": f"Bearer {admin_login.json()['token']}"},
            "qa": {"Authorization": f"Bearer {qa_login.json()['token']}"},
        }
        yield client, container, tmp_path, headers
    container.store.close()


def _ingest_text(tmp_path, client, headers) -> None:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    response = client.post(
        "/api/v1/documents",
        json={"source_uri": str(path), "corpus_id": "research"},
        headers=headers,
    )
    assert response.status_code == 200, response.text


def test_stream_endpoint_headers_and_frames(stream_api) -> None:
    client, _, tmp_path, headers = stream_api
    _ingest_text(tmp_path, client, headers["admin"])

    with client.stream(
        "POST", "/api/v1/qa/stream", json={"question": "营业收入是多少？"},
        headers=headers["qa"],
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-accel-buffering"] == "no"
        body = "".join(response.iter_text())

    raw_frames = [f for f in body.split("\n\n") if f.strip()]
    assert all(f.startswith("event: ") for f in raw_frames)
    parsed = _sse_frames(body)
    names = [name for name, _ in parsed]
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert names[1:-1] == ["delta"]

    meta = parsed[0][1]
    assert meta == {"session_id": None}
    delta = parsed[1][1]
    assert delta["text"] == "营业收入为12.5亿元[1]。"
    done = parsed[-1][1]
    assert done["content"] == "营业收入为12.5亿元[1]。"
    assert done["refused"] is False and done["refusal_reason"] is None
    assert done["latency_ms"] is not None
    assert done["disclaimer"]
    assert done["citations"] and done["citations"][0]["title"] == "三季报"
    # data 行必须是合法单行 JSON。
    assert json.loads(raw_frames[-1].split("data: ", 1)[1]) == done


def test_stream_endpoint_with_session(stream_api) -> None:
    client, _, tmp_path, headers = stream_api
    _ingest_text(tmp_path, client, headers["admin"])
    session = client.post(
        "/api/v1/qa/sessions", json={"title": "投研"}, headers=headers["qa"]
    )
    session_id = session.json()["id"]

    with client.stream(
        "POST", "/api/v1/qa/stream",
        json={"question": "营业收入是多少？", "session_id": session_id},
        headers=headers["qa"],
    ) as response:
        body = "".join(response.iter_text())
    parsed = _sse_frames(body)
    assert parsed[0][1] == {"session_id": session_id}

    history = client.get(
        f"/api/v1/qa/sessions/{session_id}/messages", headers=headers["qa"]
    ).json()
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[1]["content"] == "营业收入为12.5亿元[1]。"


def test_stream_endpoint_refusal_frame(stream_api) -> None:
    client, _, _, headers = stream_api
    with client.stream(
        "POST", "/api/v1/qa/stream", json={"question": "毫不相关的问题？"},
        headers=headers["qa"],
    ) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())
    parsed = _sse_frames(body)
    names = [name for name, _ in parsed]
    # 空库检索无命中：首个分片前拒答，无 delta 帧。
    assert names == ["meta", "refusal"]
    refusal = parsed[-1][1]
    assert refusal["refused"] is True
    assert refusal["refusal_reason"] == "no_evidence"
    assert "拒答" in refusal["content"]
    assert refusal["citations"] == []


def test_stream_endpoint_error_frame_without_traceback(tmp_path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "finrag.db"),
        data_dir=str(tmp_path / "data"),
        env="dev",
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
    )
    container = build_container(settings, chat=ExplodingChat(), embedder=None)
    container.store.save_user(User(id="admin", username="admin", role="sysadmin"))
    container.store.set_password("admin", hash_password(PASSWORD))
    container.store.save_user(User(id="qa1", username="qa1", role="analyst"))
    container.store.set_password("qa1", hash_password(PASSWORD))
    for level in (DataLevel.PUBLIC, DataLevel.INTERNAL):
        container.store.save_grant(
            PermissionGrant(
                subject="analyst",
                subject_type="role",
                corpus_id="*",
                data_level=level,
            )
        )
    # 授权器快照在 build_container 时读取；测试补授权后同步刷新。
    container.authorizer.grants = container.store.list_grants()
    app = create_app(max_upload_bytes=1024 * 1024)
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        admin_login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}
        )
        qa_login = client.post(
            "/api/v1/auth/login",
            json={"username": "qa1", "password": PASSWORD, "client": "qa"},
        )
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['token']}"
        }
        qa_headers = {"Authorization": f"Bearer {qa_login.json()['token']}"}
        path = tmp_path / "三季报.txt"
        path.write_text(_TEXT, encoding="utf-8")
        created = client.post(
            "/api/v1/documents",
            json={"source_uri": str(path), "corpus_id": "research"},
            headers=admin_headers,
        )
        assert created.status_code == 200, created.text

        with client.stream(
            "POST", "/api/v1/qa/stream", json={"question": "营业收入是多少？"},
            headers=qa_headers,
        ) as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())
    parsed = _sse_frames(body)
    names = [name for name, _ in parsed]
    assert names == ["meta", "error"]
    error = parsed[-1][1]
    assert "流式调用失败" in error["message"]
    assert "Traceback" not in body and "raise" not in body
    container.store.close()


# ---------------------------------------------------------------------------
# OpenAICompatChatProvider：流式分立超时
# ---------------------------------------------------------------------------

def _provider(**kwargs) -> OpenAICompatChatProvider:
    return OpenAICompatChatProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
        model="qwen2.5-8k",
        **kwargs,
    )


def test_stream_uses_split_read_timeout(monkeypatch) -> None:
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            return iter(["data: [DONE]"])

    @contextlib.contextmanager
    def fake_stream(*args, **kwargs):
        captured.update(kwargs)
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    provider = _provider(stream_read_timeout=12.5)
    pieces = list(
        provider.chat([ChatMessage(role="user", content="hi")], stream=True)
    )
    assert pieces == []
    timeout = captured["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == 12.5
    assert timeout.connect == 5.0 and timeout.write == 10.0 and timeout.pool == 5.0


def test_stream_read_timeout_default_and_backward_compatible() -> None:
    provider = _provider()
    assert provider.stream_read_timeout == 180.0
    assert provider.timeout == 60.0  # 构造器默认值保持向后兼容
    legacy = OpenAICompatChatProvider(
        base_url="http://x/v1", api_key="", model="m"
    )
    assert legacy.stream_read_timeout == 180.0


def test_non_stream_keeps_total_timeout(monkeypatch) -> None:
    captured: dict = {}

    def fake_post(*args, **kwargs):
        captured.update(kwargs)

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": "ok"}}]}

        return FakeResponse()

    monkeypatch.setattr(httpx, "post", fake_post)
    provider = _provider(timeout=120.0)
    reply = provider.chat([ChatMessage(role="user", content="hi")], stream=False)
    assert reply == "ok"
    assert captured["timeout"] == 120.0  # 非流式维持总 timeout


# ---------------------------------------------------------------------------
# ui/stream_client：SSE 解析与非流式回退
# ---------------------------------------------------------------------------

def test_sse_parser_handles_tcp_fragmentation() -> None:
    raw = (
        'event: meta\ndata: {"session_id": "s1"}\n\n'
        'event: delta\ndata: {"text": "营收为12.5亿元[1]"}\n\n'
        'event: delta\ndata: {"text": "，净利润3.2亿元。"}\n\n'
        'event: done\ndata: {"content": "x", "refused": false}\n\n'
    )
    # 任意边界切块（含帧中间、事件名中间、JSON 中间）。
    chunks = [raw[i:i + 7] for i in range(0, len(raw), 7)]
    parsed = list(_sse_events(iter(chunks)))
    assert [name for name, _ in parsed] == ["meta", "delta", "delta", "done"]
    assert parsed[1][1]["text"] == "营收为12.5亿元[1]"
    assert parsed[-1][1]["refused"] is False


def test_stream_ask_maps_events_to_tuples(monkeypatch) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )
    raw = (
        'event: meta\ndata: {"session_id": null}\n\n'
        'event: delta\ndata: {"text": "答"}\n\n'
        'event: refusal\ndata: {"content": "已拒答。", "refused": true,'
        ' "refusal_reason": "low_score"}\n\n'
    )
    captured: dict = {}

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield from [raw[i:i + 11] for i in range(0, len(raw), 11)]

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        captured.update(kwargs)
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    events = list(stream_ask(settings, "q", None, token="tk"))
    assert events == [
        ("delta", "答"),
        ("done", {"content": "已拒答。", "refused": True,
                  "refusal_reason": "low_score"}),
    ]
    # 请求头：Bearer 登录 token。
    assert captured["headers"]["Authorization"] == "Bearer tk"
    timeout = captured["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == 180.0


def test_stream_ask_clean_eof_without_terminal_is_error(monkeypatch) -> None:
    """SSE 连接正常结束但没有 done/refusal：不得把半截答案当成功。"""
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )
    raw = (
        'event: meta\ndata: {"session_id": null}\n\n'
        'event: delta\ndata: {"text": "半截答案"}\n\n'
    )

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield raw

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    events = list(stream_ask(settings, "q", None))
    assert events[0] == ("delta", "半截答案")
    assert events[-1][0] == "error"
    assert "终止" in events[-1][1]


def test_stream_fallback_timeout_covers_stream_read_timeout(monkeypatch) -> None:
    """非流式回退不得用 60s 总超时卡死 104–116s 的 rerank 链路。"""
    settings = Settings(
        db_path="unused",
        data_dir="unused",
        storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
        timeout=60.0,
        stream_read_timeout=180.0,
    )

    class FakeResponse:
        status_code = 404

        def iter_text(self):  # pragma: no cover
            return iter([])

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    captured: dict = {}

    def fake_api_request(settings, method, path, *, user=None, token=None, **kw):
        captured.update(kw)
        return 200, {
            "answer": "答案",
            "citations": [],
            "refused": False,
            "session_id": None,
        }

    monkeypatch.setattr(httpx, "stream", fake_stream)
    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", None))
    assert events[-1][0] == "done"
    assert captured["timeout"] == 180.0


def test_stream_ask_falls_back_on_404(monkeypatch) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    class FakeResponse:
        status_code = 404

        def iter_text(self):  # pragma: no cover
            return iter([])

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)

    def fake_api_request(settings, method, path, *, user=None, token=None, **kw):
        assert path == "/api/v1/qa/ask"
        return 200, {
            "answer": "营业收入为12.5亿元[1]。",
            "citations": [{"doc_id": "d1"}],
            "refused": False,
            "refusal_reason": None,
            "latency_ms": 12.0,
            "disclaimer": "仅供参考",
            "session_id": "s1",
        }

    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", "s1", token="tk", user="admin"))
    assert events[0] == ("fallback", None)
    done_kind, payload = events[1]
    assert done_kind == "done"
    assert payload["content"] == "营业收入为12.5亿元[1]。"
    assert payload["citations"] == [{"doc_id": "d1"}]
    assert payload["disclaimer"] == "仅供参考"


def test_stream_ask_falls_back_on_connect_error_then_reports_failure(
    monkeypatch,
) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        raise httpx.ConnectError("refused")
        yield  # pragma: no cover

    monkeypatch.setattr(httpx, "stream", fake_stream)
    captured: dict = {}

    def fake_api_request(settings, method, path, *, user=None, token=None, **kw):
        captured.update(kw)
        return 0, "无法连接 API 服务"

    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", None))
    assert events[0] == ("fallback", None)
    assert events[1][0] == "error"
    assert "回答生成失败" in events[1][1]
    # 未收到 meta：服务端从未接手，回退按正常口径落库。
    assert captured["json"]["persist_question"] is True


def test_stream_ask_timeout_after_meta_falls_back_without_repersist(
    monkeypatch,
) -> None:
    """已回 meta 后静默超时：问题已先落库，回退不得二次落库（评审 P2-3）。"""
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield 'event: meta\ndata: {"session_id": "s1"}\n\n'
            raise httpx.ReadTimeout("read timed out")

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    captured: dict = {}

    def fake_api_request(settings, method, path, *, user=None, token=None, **kw):
        captured.update(kw)
        return 200, {"answer": "回退答案", "session_id": "s1"}

    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", "s1", token="tk"))
    assert events[0] == ("fallback", None)
    assert events[1][0] == "done"
    assert captured["json"] == {
        "question": "q",
        "session_id": "s1",
        "persist_question": False,
    }


def test_stream_ask_terminal_then_transport_error_is_ignored(monkeypatch) -> None:
    """终止帧已交付后的尾部传输异常：不得回退，避免重复生成。"""
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield 'event: meta\ndata: {"session_id": null}\n\n'
            yield 'event: done\ndata: {"content": "完整答案", "refused": false}\n\n'
            raise httpx.ReadTimeout("read timed out")

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    called = {"n": 0}

    def fake_api_request(*a, **kw):  # pragma: no cover - 不应回退
        called["n"] += 1
        return 200, {}

    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", None))
    assert events == [("done", {"content": "完整答案", "refused": False})]
    assert called["n"] == 0


def test_stream_ask_midstream_failure_does_not_fallback(monkeypatch) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield 'event: delta\ndata: {"text": "半截"}\n\n'
            raise httpx.ReadTimeout("read timed out")

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    called = {"n": 0}

    def fake_api_request(*a, **kw):  # pragma: no cover - 不应回退
        called["n"] += 1
        return 200, {}

    monkeypatch.setattr(stream_client, "api_request", fake_api_request)
    events = list(stream_ask(settings, "q", None))
    assert events == [("delta", "半截"), ("error", "流式连接中断：read timed out")]
    assert called["n"] == 0


def test_stream_ask_server_error_event(monkeypatch) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )
    raw = 'event: error\ndata: {"message": "服务内部错误，请稍后重试"}\n\n'

    class FakeResponse:
        status_code = 200

        def iter_text(self):
            yield raw

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    events = list(stream_ask(settings, "q", None))
    assert events == [("error", "服务内部错误，请稍后重试")]


def test_stream_ask_401_surfaces_error(monkeypatch) -> None:
    settings = Settings(
        db_path="unused", data_dir="unused", storage_backend="local",
        api_base_url="http://127.0.0.1:8010",
    )

    class FakeResponse:
        status_code = 401

        def iter_text(self):  # pragma: no cover
            return iter([])

    @contextlib.contextmanager
    def fake_stream(method, url, **kwargs):
        yield FakeResponse()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    events = list(stream_ask(settings, "q", None))
    assert events == [("error", "登录状态已失效，请重新进入问答端。")]


def test_ask_persist_question_false_avoids_duplicate_user_message(stream_api) -> None:
    """/qa/ask 支持 persist_question=false：SSE 已落问题后回退不重复入会话。"""
    client, _container, tmp_path, headers = stream_api
    _ingest_text(tmp_path, client, headers["admin"])
    created = client.post(
        "/api/v1/qa/sessions", json={"title": "降级重放"}, headers=headers["qa"]
    )
    assert created.status_code == 200, created.text
    session_id = created.json()["id"]
    response = client.post(
        "/api/v1/qa/ask",
        json={
            "question": "营业收入是多少？",
            "session_id": session_id,
            "persist_question": False,
        },
        headers=headers["qa"],
    )
    assert response.status_code == 200, response.text
    messages = client.get(
        f"/api/v1/qa/sessions/{session_id}/messages", headers=headers["qa"]
    ).json()
    assert [m["role"] for m in messages] == ["assistant"]
