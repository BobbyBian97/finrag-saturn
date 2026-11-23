"""全链路监控：开关/采样、trace 树、指标渲染与 API 端点权限。

T2 之后口径：管理端 Bearer 会话（storage_backend=local、临时 SQLite）；
``GET /metrics`` 无鉴权（Prometheus 回环采集）；prod fail-closed 身份矩阵。
"""
from __future__ import annotations

import base64
import re

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.observability import monitor
from finrag_saturn.types import DataLevel, PermissionGrant, User

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"
# 3a：测试用 TOTP 加密主密钥（prod 档配置校验必填；仅测试值）。
_TEST_TOTP_ENC_KEY = base64.b64encode(b"A" * 32).decode()

# Prometheus 文本格式样本行：<metric>([{label="v",...}]) <number>
_SAMPLE_LINE = re.compile(
    r"^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[^}]*\})? -?\d+(\.\d+)?(e[-+]?\d+)?$"
)


class FakeChat:
    def chat(self, messages, *, stream: bool = False):
        return "营业收入为12.5亿元[1]，净利润为3.2亿元。"


def _settings(tmp_path, **overrides) -> Settings:
    values: dict[str, object] = {
        "db_path": str(tmp_path / "finrag.db"),
        "data_dir": str(tmp_path / "data"),
        "env": "dev",
        "embedding_enable": False,
        "rerank_enable": False,
        "api_key": "test",
        "storage_backend": "local",
    }
    values.update(overrides)
    # 3a：prod 档必须持 TOTP 加密主密钥（Settings 校验 fail-closed）。
    if values.get("env") == "prod":
        values.setdefault("totp_enc_key", _TEST_TOTP_ENC_KEY)
    return Settings(**values)  # type: ignore[arg-type]


def _make_api(tmp_path, **overrides):
    settings = _settings(tmp_path, **overrides)
    container = build_container(settings, chat=FakeChat(), embedder=None)
    # dev 空库会自动预置 admin；prod 不会，统一显式落三员账号行。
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
    app = create_app(settings=settings)
    app.dependency_overrides[get_container] = lambda: container
    return app, container


def _login(
    client: TestClient, username: str = "admin", *, client_kind: str = "admin"
) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD, "client": client_kind},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


@pytest.fixture(autouse=True)
def _reset_monitor():
    monitor.reset()
    yield
    monitor.reset()


@pytest.fixture()
def api(tmp_path):
    app, container = _make_api(tmp_path)
    with TestClient(app) as client:
        headers = {
            "admin": _login(client),
            "qa": _login(client, "qa1", client_kind="qa"),
        }
        yield client, container, tmp_path, headers
    container.store.close()


def _ingest(client: TestClient, tmp_path, admin: dict[str, str]) -> str:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    resp = client.post(
        "/api/v1/documents",
        json={
            "source_uri": str(path),
            "corpus_id": "research",
            "data_level": "internal",
        },
        headers=admin,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


# ---------------------------------------------------------------------------
# 核心 tracing / metrics
# ---------------------------------------------------------------------------


def test_disabled_monitor_is_noop() -> None:
    monitor.configure(Settings(monitoring_enable=False))
    with monitor.trace("any", force=True):
        with monitor.span("stage"):
            pass
    assert monitor.enabled is False
    assert len(monitor.traces) == 0
    assert monitor.metrics.snapshot()["counters"] == []


def test_trace_span_tree(tmp_path) -> None:
    monitor.configure(_settings(tmp_path, monitoring_slow_ms=0))
    with monitor.trace("http.request", method="GET") as trace:
        assert trace.sampled is True
        with monitor.span("stage.a") as span:
            span.set_attribute("hits", 3)
            with monitor.span("stage.b"):
                pass

    recent = monitor.recent_traces()
    assert len(recent) == 1
    detail = monitor.get_trace(recent[0]["trace_id"])
    assert detail is not None
    assert [item["name"] for item in detail["spans"]] == [
        "http.request",
        "stage.a",
        "stage.b",
    ]
    root, stage_a, stage_b = detail["spans"]
    assert stage_a["parent_id"] == root["span_id"]
    assert stage_b["parent_id"] == stage_a["span_id"]
    assert stage_a["attributes"]["hits"] == 3
    assert detail["status"] == "ok"


def test_sampling_and_forced_trace(tmp_path) -> None:
    monitor.configure(_settings(tmp_path, env="prod", monitoring_sample_rate=0.0))
    with monitor.trace("unsampled"):
        pass
    assert len(monitor.traces) == 0

    with monitor.trace("sampled", trace_id="trace-abc-001", force=True) as trace:
        assert trace.trace_id == "trace-abc-001"
        assert trace.sampled is True
    assert monitor.get_trace("trace-abc-001") is not None


def test_environment_defaults(tmp_path) -> None:
    monitor.configure(_settings(tmp_path, env="dev", monitoring_sample_rate=-1))
    assert monitor.sample_rate == 1.0
    assert monitor.log_format == "text"

    monitor.configure(_settings(tmp_path, env="prod", monitoring_sample_rate=-1))
    assert monitor.sample_rate == 0.2
    assert monitor.log_format == "json"


def test_metrics_snapshot_and_prometheus(tmp_path) -> None:
    monitor.configure(_settings(tmp_path))
    labels = (("method", "GET"), ("path", "/healthz"), ("status", "200"))
    monitor.metrics.inc_counter("finrag_http_requests_total", labels=labels)
    monitor.metrics.observe(
        "finrag_http_request_duration_seconds", 0.012, labels=(("method", "GET"),)
    )
    monitor.metrics.set_gauge("finrag_inflight_requests", 2)

    snapshot = monitor.metrics.snapshot()
    assert snapshot["counters"][0]["value"] == 1
    assert snapshot["gauges"][0]["value"] == 2
    histogram = snapshot["histograms"][0]
    assert histogram["count"] == 1
    assert histogram["p95_ms"] == pytest.approx(12.0)

    text = monitor.render_prometheus()
    assert "# TYPE finrag_http_requests_total counter" in text
    # exposition 0.0.4 元数据：已知指标族带 # HELP（单行、无正文/身份/密钥）。
    assert "# HELP finrag_http_requests_total " in text
    assert "# HELP finrag_http_request_duration_seconds " in text
    assert (
        'finrag_http_requests_total{method="GET",path="/healthz",status="200"} 1'
        in text
    )
    assert "# TYPE finrag_http_request_duration_seconds histogram" in text
    assert 'finrag_http_request_duration_seconds_bucket{method="GET",le="+Inf"} 1' in text
    assert "finrag_http_request_duration_seconds_count{method=\"GET\"} 1" in text


# ---------------------------------------------------------------------------
# API 集成
# ---------------------------------------------------------------------------


def test_http_trace_and_trace_id_propagation(api) -> None:
    client, _, _, headers = api
    resp = client.get("/healthz", headers={"X-Trace-Id": "trace-abc-001"})
    assert resp.status_code == 200
    assert resp.headers["X-Trace-Id"] == "trace-abc-001"

    detail = client.get(
        "/api/v1/monitor/traces/trace-abc-001", headers=headers["admin"]
    ).json()
    assert detail["attributes"]["route"] == "/healthz"
    assert detail["attributes"]["status_code"] == 200
    assert detail["spans"][0]["name"] == "http.request"

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "finrag_http_requests_total" in metrics.text


def test_qa_trace_contains_full_chain(api) -> None:
    client, _, tmp_path, headers = api
    _ingest(client, tmp_path, headers["admin"])
    resp = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=headers["qa"],
    )
    assert resp.status_code == 200, resp.text
    trace_id = resp.headers["X-Trace-Id"]

    detail = client.get(
        f"/api/v1/monitor/traces/{trace_id}", headers=headers["admin"]
    ).json()
    names = {span["name"] for span in detail["spans"]}
    expected = {
        "http.request",
        "qa.ask",
        "qa.authorize",
        "qa.retrieve",
        "retrieval.bm25",
        "qa.generate",
        "generation.llm",
        "audit.record",
    }
    assert expected <= names
    assert detail["status"] == "ok"

    listed = client.get("/api/v1/monitor/traces", headers=headers["admin"]).json()
    assert listed["enabled"] is True
    assert any(item["trace_id"] == trace_id for item in listed["traces"])


def test_qa_and_ingest_counters_in_prometheus(api) -> None:
    client, _, tmp_path, headers = api
    _ingest(client, tmp_path, headers["admin"])
    resp = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=headers["qa"],
    )
    assert resp.status_code == 200, resp.text

    metrics = client.get("/metrics").text
    assert 'finrag_ingest_total{format="txt",status="ok"}' in metrics
    assert 'finrag_qa_outcomes_total{outcome="answered"}' in metrics
    assert "finrag_qa_citations_count 1" in metrics


def test_monitoring_disabled_endpoints(tmp_path) -> None:
    app, container = _make_api(tmp_path, monitoring_enable=False)
    with TestClient(app) as client:
        admin = _login(client)
        assert client.get("/api/v1/monitor/status").json()["enabled"] is False
        assert client.get("/api/v1/monitor/traces", headers=admin).status_code == 404
        assert client.get("/api/v1/monitor/metrics", headers=admin).status_code == 404
        assert client.get("/metrics").status_code == 404
        assert client.get("/healthz").json() == {"status": "ok"}
        assert len(monitor.traces) == 0
    container.store.close()


def test_prometheus_metrics_unauthenticated_format(api) -> None:
    """采集入口：无任何凭据可用、0.0.4 文本格式、且不含敏感信息。"""
    client, _, _, _ = api
    resp = client.get("/metrics")  # 无 Authorization / 无身份头
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in resp.headers["content-type"]

    lines = resp.text.splitlines()
    assert lines
    assert all(
        line.startswith("#") or _SAMPLE_LINE.match(line)
        for line in lines
        if line
    )
    for required in (
        "finrag_http_requests_total",
        "finrag_http_request_duration_seconds_bucket",
        "finrag_http_request_duration_seconds_count",
        "finrag_inflight_requests",
    ):
        assert any(line.startswith(required) for line in lines), required
    # 聚合值中不得出现口令/会话令牌。
    assert PASSWORD not in resp.text
    assert "Bearer " not in resp.text


def test_prod_monitor_requires_viewer_role(tmp_path) -> None:
    app, container = _make_api(tmp_path, env="prod")
    # secadmin 可登录管理端但不在监控查看角色内（三员分立的负例）；
    # auditor 与 sysadmin 同为监控查看角色。
    container.store.save_user(User(id="sec", username="sec", role="secadmin"))
    container.store.set_password("sec", hash_password(PASSWORD))
    container.store.save_user(User(id="aud", username="aud", role="auditor"))
    container.store.set_password("aud", hash_password(PASSWORD))
    with TestClient(app) as client:
        # 管理面口径：无 Bearer 一律 401，伪造身份头不再被采信
        # （与其他管理端点语义一致，绝不落入匿名）。
        forged = client.get(
            "/api/v1/monitor/traces", headers={"X-FinRAG-User": "admin"}
        )
        assert forged.status_code == 401
        assert client.get("/api/v1/monitor/traces").status_code == 401

        sysadmin = _login(client, "admin")
        assert (
            client.get("/api/v1/monitor/traces", headers=sysadmin).status_code == 200
        )
        assert client.get("/api/v1/monitor/metrics", headers=sysadmin).status_code == 200

        auditor = _login(client, "aud")
        assert (
            client.get("/api/v1/monitor/traces", headers=auditor).status_code == 200
        )

        secadmin = _login(client, "sec")
        assert (
            client.get("/api/v1/monitor/traces", headers=secadmin).status_code == 403
        )
        assert (
            client.get("/api/v1/monitor/traces/none", headers=secadmin).status_code
            == 403
        )
        assert (
            client.get("/api/v1/monitor/metrics", headers=secadmin).status_code == 403
        )

        # 采集入口在 prod 同样无鉴权（只读聚合值，无正文/身份/密钥）。
        anonymous = client.get("/metrics")
        assert anonymous.status_code == 200
        assert "finrag_http_requests_total" in anonymous.text
    container.store.close()


def test_monitor_ui_navigation_subset_of_api_viewer_roles() -> None:
    """UI 可导航集合 ⊆ API 放行集合：监控页两端口径必须一致。

    锚定 T3 集成回归（曾因合并冲突给 secadmin 开了 UI monitor 而 API
    仍拒绝，点进监控页必然 403）：UI 给某角色开 monitor，API 的
    ``_VIEWER_ROLES`` 必须放行该角色。
    """
    from finrag_saturn.api.routers.monitor import _VIEWER_ROLES
    from finrag_saturn.ui.admin_app import _ROLE_PAGES

    # 监控查看权收敛为生产真实角色：sysadmin + auditor（无 admin 死条目）。
    assert _VIEWER_ROLES == frozenset({"sysadmin", "auditor"})
    for role, pages in _ROLE_PAGES.items():
        if "monitor" in pages:
            assert role in _VIEWER_ROLES, (
                f"UI 给 {role} 开了 monitor 页但 API 不放行，点入必然 403"
            )
    # secadmin 只管账号治理：UI 不开监控页，API 同样拒绝。
    assert "monitor" not in _ROLE_PAGES["secadmin"]


def test_http_errors_total_counts_unhandled_exception(tmp_path) -> None:
    """finrag_http_errors_total：未处理异常（5xx）在 /metrics 单独可见。"""
    app, container = _make_api(tmp_path)

    @app.get("/boom")
    def _boom() -> dict[str, str]:
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/boom").status_code == 500
        text = client.get("/metrics").text
    assert 'finrag_http_errors_total{method="GET"} 1' in text
    # 异常路径中间件不做路由归一，path 标签保持 unmatched。
    assert 'finrag_http_requests_total{method="GET",path="unmatched",status="500"}' in text
    assert "# HELP finrag_http_errors_total " in text
    container.store.close()


def test_access_log_user_field_sanitized(tmp_path) -> None:
    """访问日志 user 字段防注入：可伪造 X-FinRAG-User 去控制字符并截断。"""
    import logging

    from finrag_saturn.api.monitoring import sanitize_log_value

    assert sanitize_log_value(None) == "-"
    assert sanitize_log_value("") == "-"
    hostile = "alice\r\n2000-01-01 INFO FAKE-LOG-LINE admin=x\t" + "A" * 200
    cleaned = sanitize_log_value(hostile)
    assert "\n" not in cleaned and "\r" not in cleaned and "\t" not in cleaned
    assert len(cleaned) == 64

    class _Collector(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.users: list[str] = []

        def emit(self, record: logging.LogRecord) -> None:
            if record.__dict__.get("event") == "http_request":
                self.users.append(record.__dict__.get("user", "?"))

    collector = _Collector()
    access = logging.getLogger("finrag.access")
    access.addHandler(collector)
    app, container = _make_api(tmp_path)
    try:
        with TestClient(app) as client:
            client.get("/healthz", headers={"X-FinRAG-User": hostile})
            client.get("/healthz")
    finally:
        access.removeHandler(collector)
        container.store.close()

    # 中间件真实链路：伪造值清洗后单行有界；未携带时落 "-"。
    assert len(collector.users) == 2
    assert collector.users[0] == cleaned
    assert "\n" not in collector.users[0]
    assert collector.users[1] == "-"


def test_log_file_rotation_handler(tmp_path) -> None:
    """monitoring_log_file 落盘通道按大小轮转（RotatingFileHandler 50MB x 5）。"""
    import logging
    from logging.handlers import RotatingFileHandler

    from finrag_saturn.observability.logging_setup import configure_logging

    log_file = tmp_path / "finrag.log"
    try:
        configure_logging(
            level="INFO", env="prod", log_format="json", log_file=str(log_file)
        )
        rotating = [
            handler
            for handler in logging.getLogger("finrag").handlers
            if isinstance(handler, RotatingFileHandler)
        ]
        assert len(rotating) == 1
        assert rotating[0].maxBytes == 50 * 1024 * 1024
        assert rotating[0].backupCount == 5

        logging.getLogger("finrag").info("rotation-check")
        rotating[0].flush()
        assert log_file.exists()
    finally:
        # 恢复套件常用形态（dev 文本、无文件通道），避免污染其他用例。
        configure_logging(level="INFO", env="dev", log_format="auto", log_file="")


def test_context_restore_cross_thread_fallback() -> None:
    """SSE 跨线程收尾：他线程/拷贝上下文里 token 失效时回退 set(previous)。

    Starlette ``iterate_in_threadpool`` 每次迭代各自拷贝上下文，跨 yield
    的生成器在另一线程 ``reset`` 时抛 ValueError——_restore 必须退化为
    ``set`` 回原值（T3 流式链路收尾回归，见 tracing._restore docstring）。
    """
    import contextvars
    import threading

    from finrag_saturn.observability.tracing import _restore

    var = contextvars.ContextVar("t3_restore_test", default="")
    previous = ""
    token = var.set("in-flight")
    result: dict[str, str] = {}

    def worker() -> None:
        _restore(var, token, previous)
        result["value"] = var.get()

    # 拷贝上下文（线程池迭代的真实形态）。
    contextvars.copy_context().run(worker)
    assert result["value"] == previous

    # 裸新线程同样走回退路径。
    result["value"] = "unset"
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert result["value"] == previous

    # 原线程内 token 仍有效：正常 reset 恢复 previous，不破坏语义。
    _restore(var, token, previous)
    assert var.get() == previous
