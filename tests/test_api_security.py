"""T0-4 API 面中间件测试：安全响应头、按身份限流、CORS 白名单、prod 文档关闭。

全部 TestClient + 临时 SQLite + dependency_overrides；限流阈值用小值触发，
滑动窗口语义用注入时钟直接单测（不真实等待）。
"""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import SESSION_COOKIE_NAME, get_container
from finrag_saturn.api.security_middleware import (
    RATE_LIMIT_CODE,
    SecurityHeadersMiddleware,
    _SlidingWindow,
    cors_settings_from_string,
)
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.types import User

PASSWORD = "Str0ng-Passw0rd!"
# 3a：测试用 TOTP 加密主密钥（prod 档配置校验必填；仅测试值）。
_TEST_TOTP_ENC_KEY = base64.b64encode(b"A" * 32).decode()


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "ok"


def _settings(tmp_path, *, env: str = "dev", **overrides) -> Settings:
    # 3a：prod 档必须持 TOTP 加密主密钥（Settings 校验 fail-closed）。
    if env == "prod":
        overrides.setdefault("totp_enc_key", _TEST_TOTP_ENC_KEY)
    return Settings(
        db_path=str(tmp_path / f"finrag-{env}-sec.db"),
        data_dir=str(tmp_path / "data"),
        env=env,
        embedding_enable=False,
        rerank_enable=False,
        api_key="test",
        storage_backend="local",
        **overrides,
    )


def _make_app(settings: Settings):
    container = build_container(settings, chat=FakeChat(), embedder=None)
    container.store.save_user(User(id="admin", username="admin", role="sysadmin"))
    container.store.set_password("admin", hash_password(PASSWORD))
    app = create_app(settings=settings)
    app.dependency_overrides[get_container] = lambda: container
    return app, container


def _login_token(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def limited_api(tmp_path):
    """小阈值限流应用：Bearer 3 cpm，匿名问答 2 qpm。"""
    settings = _settings(
        tmp_path, rate_limit_auth_cpm=3, rate_limit_anonymous_qpm=2
    )
    app, container = _make_app(settings)
    with TestClient(app) as client:
        yield client, container
    container.store.close()


# ---------------------------------------------------------------------------
# 滑动窗口（注入时钟，不真实等待）
# ---------------------------------------------------------------------------


def test_sliding_window_allows_within_limit_and_rejects_after() -> None:
    window = _SlidingWindow(2, 60.0)
    assert window.allow("k", 0.0) == (True, 0)
    assert window.allow("k", 1.0) == (True, 0)
    # 超限：保留已记录命中计算 Retry-After（首个命中 0.0 + 窗口 60 - 当前 2 → 58）。
    assert window.allow("k", 2.0) == (False, 58)
    assert window.allow("k", 2.5) == (False, 58)


def test_sliding_window_prunes_expired_and_keys_are_independent() -> None:
    window = _SlidingWindow(1, 10.0)
    assert window.allow("a", 0.0) == (True, 0)
    assert window.allow("a", 5.0) == (False, 5)
    # 0.0 已滑出窗口 → 重新放行；另一键不受影响。
    assert window.allow("a", 10.5) == (True, 0)
    assert window.allow("b", 10.6) == (True, 0)
    # 10.6 + 窗口 10 - 当前 10.7 = 9.9 → Retry-After 向上取整 10 秒。
    assert window.allow("b", 10.7) == (False, 10)


def test_cors_settings_from_string() -> None:
    assert cors_settings_from_string("") == []
    assert cors_settings_from_string("   ") == []
    assert cors_settings_from_string("https://a.io, https://b.io ,https://a.io") == [
        "https://a.io",
        "https://b.io",
    ]
    with pytest.raises(ValueError, match="不允许"):
        cors_settings_from_string("https://a.io,*")


# ---------------------------------------------------------------------------
# 安全响应头（纯 ASGI 直接驱动，验证 SSE 缓存头不被覆盖）
# ---------------------------------------------------------------------------


def _plain_asgi(content_type: bytes, extra: tuple = (), *, body: bytes = b"{}"):
    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", content_type), *extra],
            }
        )
        await send({"type": "http.response.body", "body": body})

    return app


def test_security_headers_injected_on_plain_responses() -> None:
    # 裸 ASGI 应用不处理 lifespan，故不进入 with 上下文（免启动握手）。
    app: ASGIApp = SecurityHeadersMiddleware(
        _plain_asgi(b"application/json", extra=((b"x-custom", b"1"),))
    )
    client = TestClient(app)
    headers = client.get("/").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert headers["x-custom"] == "1"  # 已有头不被覆盖


def test_security_headers_do_not_override_sse_cache_control() -> None:
    sse_headers = (
        (b"cache-control", b"no-cache, no-transform"),
        (b"x-accel-buffering", b"no"),
    )
    app: ASGIApp = SecurityHeadersMiddleware(
        _plain_asgi(b"text/event-stream", extra=sse_headers, body=b"data: hi\n\n")
    )
    client = TestClient(app)
    headers = client.get("/api/v1/qa/stream").headers
    # SSE 保留端点自带缓存声明，不追加 no-store；安全头照常注入。
    assert headers["cache-control"] == "no-cache, no-transform"
    assert headers["x-content-type-options"] == "nosniff"


@pytest.fixture()
def bare_api(tmp_path):
    """env=test（dev 回退档），默认限流阈值，供安全头/文档开关断言。"""
    app, container = _make_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client, container
    container.store.close()


def test_security_headers_on_healthz_and_api_errors(bare_api) -> None:
    client, _ = bare_api
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert health.headers["referrer-policy"] == "no-referrer"
    assert "permissions-policy" in health.headers
    # /healthz 不属于 /api/ 前缀：不追加 no-store。
    assert "cache-control" not in health.headers

    # API 401（无凭证）也走安全头 + no-store。
    denied = client.get("/api/v1/documents")
    assert denied.status_code == 401
    assert denied.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in denied.headers["cache-control"].lower()


def test_docs_routes_hidden_in_prod_but_present_in_dev(tmp_path) -> None:
    prod_app, prod_container = _make_app(_settings(tmp_path, env="prod"))
    dev_app, dev_container = _make_app(_settings(tmp_path, env="dev"))
    try:
        with TestClient(prod_app) as prod:
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert prod.get(path).status_code == 404, path
        with TestClient(dev_app) as dev:
            assert dev.get("/docs").status_code == 200
            assert dev.get("/openapi.json").status_code == 200
    finally:
        prod_container.store.close()
        dev_container.store.close()


def test_cors_wildcard_rejected_at_startup(tmp_path) -> None:
    settings = _settings(tmp_path, cors_allow_origins="*")
    with pytest.raises(ValueError, match="不允许"):
        create_app(settings=settings)


def test_cors_whitelist_echoes_allowed_origin_only(tmp_path) -> None:
    settings = _settings(
        tmp_path, cors_allow_origins="https://qa.example.com,https://admin.example.com"
    )
    app, container = _make_app(settings)
    try:
        with TestClient(app) as client:
            preflight = client.options(
                "/api/v1/qa/ask",
                headers={
                    "Origin": "https://qa.example.com",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            assert preflight.status_code == 200
            assert (
                preflight.headers["access-control-allow-origin"]
                == "https://qa.example.com"
            )
            assert preflight.headers["access-control-allow-credentials"] == "true"

            evil = client.get("/healthz", headers={"Origin": "https://evil.example"})
            assert "access-control-allow-origin" not in evil.headers
    finally:
        container.store.close()


def test_cors_disabled_by_default_has_no_cors_headers(bare_api) -> None:
    client, _ = bare_api
    response = client.get(
        "/healthz", headers={"Origin": "https://qa.example.com"}
    )
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


# ---------------------------------------------------------------------------
# 按身份限流（小阈值触发 429；豁免与不计数通道）
# ---------------------------------------------------------------------------


def test_bearer_user_bucket_returns_429_with_retry_after(limited_api) -> None:
    client, container = limited_api
    token = _login_token(client)
    # 同一 user_id 连发：3 次内放行，第 4 次 429。
    for _ in range(3):
        assert client.get("/api/v1/auth/me", headers=_bearer(token)).status_code == 200
    fourth = client.get("/api/v1/auth/me", headers=_bearer(token))
    assert fourth.status_code == 429
    assert fourth.json() == {
        "code": RATE_LIMIT_CODE,
        "message": "请求过于频繁，请稍后重试",
        "detail": "",
    }
    assert int(fourth.headers["retry-after"]) >= 1
    # 429 短路响应也带安全头（SecurityHeaders 在最外层）。
    assert fourth.headers["x-content-type-options"] == "nosniff"
    # 其他用户不受牵连：独立 user_id 预算。
    container.store.save_user(User(id="aud", username="aud", role="auditor"))
    container.store.set_password("aud", hash_password(PASSWORD))
    other = client.post(
        "/api/v1/auth/login", json={"username": "aud", "password": PASSWORD}
    )
    assert other.status_code == 200
    assert (
        client.get("/api/v1/auth/me", headers=_bearer(other.json()["token"])).status_code
        == 200
    )


def _chunked_body(total: int = 4096, chunk: int = 512):
    sent = 0
    while sent < total:
        yield b"x" * min(chunk, total - sent)
        sent += chunk


def test_chunked_json_body_over_limit_rejected_before_auth(tmp_path) -> None:
    settings = _settings(tmp_path, max_request_bytes=1024)
    app, container = _make_app(settings)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/auth/login",
                content=_chunked_body(),
                headers={"Content-Type": "application/json"},
            )
        assert response.status_code == 413
        assert response.json()["code"] == "RequestTooLargeError"
    finally:
        container.store.close()


def test_content_length_json_body_over_limit_rejected(tmp_path) -> None:
    settings = _settings(tmp_path, max_request_bytes=1024)
    app, container = _make_app(settings)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/auth/login",
                content=b"{" + b"x" * 2048 + b"}",
                headers={"Content-Type": "application/json"},
            )
        assert response.status_code == 413
        assert response.json()["code"] == "RequestTooLargeError"
    finally:
        container.store.close()


def test_chunked_upload_over_limit_rejected_before_parse(tmp_path) -> None:
    settings = _settings(tmp_path, max_upload_bytes=1024)
    app, container = _make_app(settings)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/files",
                content=_chunked_body(),
                headers={"Content-Type": "multipart/form-data; boundary=x"},
            )
        assert response.status_code == 413
        assert response.json()["code"] == "FileTooLargeError"
    finally:
        container.store.close()


def test_cookie_only_requests_use_user_bucket(limited_api) -> None:
    client, _ = limited_api
    token = _login_token(client)
    client.cookies.jar.clear()
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={token}"}
    for _ in range(3):
        assert client.get("/api/v1/auth/me", headers=cookie).status_code == 200
    fourth = client.get("/api/v1/auth/me", headers=cookie)
    assert fourth.status_code == 429
    assert int(fourth.headers["retry-after"]) >= 1


@pytest.fixture()
def login_limited_api(tmp_path):
    """登录端点小阈值：2 次/分/IP。"""
    settings = _settings(tmp_path, rate_limit_login_per_min=2)
    app, container = _make_app(settings)
    with TestClient(app) as client:
        yield client, container
    container.store.close()


def test_cookie_duplicate_and_quoted_uses_starlette_semantics(limited_api) -> None:
    """同名/带引号 Cookie 必须按 Starlette 解析结果计入用户桶，不能绕过。"""
    client, _ = limited_api
    token = _login_token(client)
    client.cookies.jar.clear()
    cookie = {"Cookie": f'finrag_session=bogus; finrag_session="{token}"'}
    for _ in range(3):
        assert client.get("/api/v1/auth/me", headers=cookie).status_code == 200
    assert client.get("/api/v1/auth/me", headers=cookie).status_code == 429


def test_invalid_cookie_counts_anonymous_quota(limited_api) -> None:
    """无效 Cookie 不能成为绕过匿名问答配额的通道。"""
    client, _ = limited_api
    cookie = {"Cookie": "finrag_session=not-a-valid-token"}
    for _ in range(2):
        response = client.post(
            "/api/v1/qa/ask", json={"question": ""}, headers=cookie
        )
        assert response.status_code in {200, 401}
    assert (
        client.post("/api/v1/qa/ask", json={"question": ""}, headers=cookie)
        .status_code
        == 429
    )


def test_prod_identity_header_is_rate_limited(tmp_path) -> None:
    """prod 伪造身份头必 403，但不能免限流形成审计洪泛。"""
    settings = _settings(
        tmp_path, env="prod", rate_limit_anonymous_qpm=2
    )
    app, container = _make_app(settings)
    try:
        with TestClient(app) as client:
            headers = {"X-FinRAG-User": "admin"}
            for _ in range(2):
                assert (
                    client.post(
                        "/api/v1/qa/ask", json={"question": ""}, headers=headers
                    ).status_code
                    == 403
                )
            assert (
                client.post(
                    "/api/v1/qa/ask", json={"question": ""}, headers=headers
                ).status_code
                == 429
            )
    finally:
        container.store.close()


def test_login_endpoint_rate_limited_per_ip(login_limited_api) -> None:
    client, _ = login_limited_api
    bad = {"username": "admin", "password": "wrong-password"}
    for _ in range(2):
        assert client.post("/api/v1/auth/login", json=bad).status_code == 401
    third = client.post("/api/v1/auth/login", json=bad)
    assert third.status_code == 429
    assert int(third.headers["retry-after"]) >= 1


def test_anonymous_bucket_limits_only_qa_ask(limited_api) -> None:
    client, _ = limited_api
    for _ in range(2):
        ask = client.post("/api/v1/qa/ask", json={"question": ""})
        assert ask.status_code == 200
        assert ask.json()["refused"] is True
    third = client.post("/api/v1/qa/ask", json={"question": ""})
    assert third.status_code == 429
    assert int(third.headers["retry-after"]) >= 1
    # 匿名管理端请求不计入问答配额（也不 429）。
    for _ in range(5):
        assert client.get("/api/v1/documents").status_code == 401


def test_healthz_and_options_exempt_from_rate_limit(limited_api) -> None:
    client, _ = limited_api
    for _ in range(10):
        assert client.get("/healthz").status_code == 200
    options = client.options("/api/v1/qa/ask")
    assert options.status_code != 429  # 无 CORS 时为 405，但绝不 429


def test_x_finrag_user_requests_not_counted(limited_api) -> None:
    client, _ = limited_api
    headers = {"X-FinRAG-User": "admin"}
    for i in range(12):
        ask = client.post("/api/v1/qa/ask", json={"question": ""}, headers=headers)
        assert ask.status_code == 200, f"第 {i + 1} 次被限流：{ask.status_code}"


def test_invalid_bearer_not_counted(limited_api) -> None:
    client, _ = limited_api
    headers = _bearer("bogus-token")
    for _ in range(6):
        response = client.get("/api/v1/documents", headers=headers)
        assert response.status_code == 401


def test_malformed_authorization_passes_through_to_deps(limited_api) -> None:
    client, _ = limited_api
    response = client.get(
        "/api/v1/documents", headers={"Authorization": "Basic abc"}
    )
    assert response.status_code == 401
    # Cookie 兜底不受影响：Authorization 完全缺失时仍可走 Cookie 通道。
    token = _login_token(client)
    client.cookies.jar.clear()
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={token}"}
    assert client.get("/api/v1/auth/me", headers=cookie).status_code == 200
