"""全链路监控：开关/采样、trace 树、指标渲染与 API 端点权限。

T2 之后口径：管理端 Bearer 会话（storage_backend=local、临时 SQLite）；
``GET /metrics`` 无鉴权（Prometheus 回环采集）；prod fail-closed 身份矩阵。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.core.security.passwords import hash_password
from finrag_saturn.observability import monitor
from finrag_saturn.types import User

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
)
PASSWORD = "Str0ng-Passw0rd!"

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
    return Settings(**values)  # type: ignore[arg-type]


def _make_api(tmp_path, **overrides):
    settings = _settings(tmp_path, **overrides)
    container = build_container(settings, chat=FakeChat(), embedder=None)
    # dev 空库会自动预置 admin；prod 不会，统一显式落三员账号行。
    container.store.save_user(User(id="admin", username="admin", role="sysadmin"))
    container.store.set_password("admin", hash_password(PASSWORD))
    app = create_app(settings=settings)
    app.dependency_overrides[get_container] = lambda: container
    return app, container


def _login(client: TestClient, username: str = "admin") -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD},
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
        admin = _login(client)
        yield client, container, tmp_path, admin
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
    client, _, _, admin = api
    resp = client.get("/healthz", headers={"X-Trace-Id": "trace-abc-001"})
    assert resp.status_code == 200
    assert resp.headers["X-Trace-Id"] == "trace-abc-001"

    detail = client.get(
        "/api/v1/monitor/traces/trace-abc-001", headers=admin
    ).json()
    assert detail["attributes"]["route"] == "/healthz"
    assert detail["attributes"]["status_code"] == 200
    assert detail["spans"][0]["name"] == "http.request"

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "finrag_http_requests_total" in metrics.text


def test_qa_trace_contains_full_chain(api) -> None:
    client, _, tmp_path, admin = api
    _ingest(client, tmp_path, admin)
    resp = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=admin,
    )
    assert resp.status_code == 200, resp.text
    trace_id = resp.headers["X-Trace-Id"]

    detail = client.get(
        f"/api/v1/monitor/traces/{trace_id}", headers=admin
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

    listed = client.get("/api/v1/monitor/traces", headers=admin).json()
    assert listed["enabled"] is True
    assert any(item["trace_id"] == trace_id for item in listed["traces"])


def test_qa_and_ingest_counters_in_prometheus(api) -> None:
    client, _, tmp_path, admin = api
    _ingest(client, tmp_path, admin)
    resp = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=admin,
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
    # secadmin 可登录管理端但不在监控查看角色内（三员分立的负例）。
    container.store.save_user(User(id="sec", username="sec", role="secadmin"))
    container.store.set_password("sec", hash_password(PASSWORD))
    with TestClient(app) as client:
        # prod fail-closed：伪造身份头不再被采信。
        forged = client.get(
            "/api/v1/monitor/traces", headers={"X-FinRAG-User": "admin"}
        )
        assert forged.status_code == 403

        sysadmin = _login(client, "admin")
        assert (
            client.get("/api/v1/monitor/traces", headers=sysadmin).status_code == 200
        )
        assert client.get("/api/v1/monitor/metrics", headers=sysadmin).status_code == 200

        secadmin = _login(client, "sec")
        assert (
            client.get("/api/v1/monitor/traces", headers=secadmin).status_code == 403
        )

        # 采集入口在 prod 同样无鉴权（只读聚合值，无正文/身份/密钥）。
        anonymous = client.get("/metrics")
        assert anonymous.status_code == 200
        assert "finrag_http_requests_total" in anonymous.text
    container.store.close()
