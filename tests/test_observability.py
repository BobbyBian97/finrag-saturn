"""全链路监控：开关/采样、trace 树、指标渲染与 API 端点权限。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from finrag_saturn.api.app import create_app
from finrag_saturn.api.deps import get_container
from finrag_saturn.bootstrap import build_container
from finrag_saturn.config import Settings
from finrag_saturn.observability import monitor
from finrag_saturn.types import User

_TEXT = (
    "星环科技2025年第三季度报告显示，公司实现营业收入12.5亿元，同比增长20%。"
    "归属于上市公司股东的净利润为3.2亿元，同比增长15%。"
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
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _reset_monitor():
    monitor.reset()
    yield
    monitor.reset()


@pytest.fixture()
def api(tmp_path):
    app = create_app()
    container = build_container(_settings(tmp_path), chat=FakeChat(), embedder=None)
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        yield client, container, tmp_path
    container.store.close()


def _admin() -> dict[str, str]:
    return {"X-FinRAG-User": "admin"}


def _ingest(client: TestClient, tmp_path) -> str:
    path = tmp_path / "三季报.txt"
    path.write_text(_TEXT, encoding="utf-8")
    resp = client.post(
        "/api/v1/documents",
        json={"source_uri": str(path), "corpus_id": "research"},
        headers=_admin(),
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
    client, _, _ = api
    resp = client.get("/healthz", headers={"X-Trace-Id": "trace-abc-001"})
    assert resp.status_code == 200
    assert resp.headers["X-Trace-Id"] == "trace-abc-001"

    detail = client.get(
        "/api/v1/monitor/traces/trace-abc-001", headers=_admin()
    ).json()
    assert detail["attributes"]["route"] == "/healthz"
    assert detail["attributes"]["status_code"] == 200
    assert detail["spans"][0]["name"] == "http.request"

    metrics = client.get("/metrics", headers=_admin())
    assert metrics.status_code == 200
    assert "finrag_http_requests_total" in metrics.text


def test_qa_trace_contains_full_chain(api) -> None:
    client, _, tmp_path = api
    _ingest(client, tmp_path)
    resp = client.post(
        "/api/v1/qa/ask",
        json={"question": "营业收入是多少？"},
        headers=_admin(),
    )
    assert resp.status_code == 200, resp.text
    trace_id = resp.headers["X-Trace-Id"]

    detail = client.get(
        f"/api/v1/monitor/traces/{trace_id}", headers=_admin()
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

    listed = client.get("/api/v1/monitor/traces", headers=_admin()).json()
    assert listed["enabled"] is True
    assert any(item["trace_id"] == trace_id for item in listed["traces"])


def test_monitoring_disabled_endpoints(tmp_path) -> None:
    app = create_app()
    container = build_container(
        _settings(tmp_path, monitoring_enable=False), chat=FakeChat(), embedder=None
    )
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        assert client.get("/api/v1/monitor/status").json()["enabled"] is False
        assert (
            client.get("/api/v1/monitor/traces", headers=_admin()).status_code == 404
        )
        assert client.get("/api/v1/monitor/metrics", headers=_admin()).status_code == 404
        assert client.get("/metrics", headers=_admin()).status_code == 404
        assert client.get("/healthz").json() == {"status": "ok"}
        assert len(monitor.traces) == 0
    container.store.close()


def test_prod_monitor_requires_admin_or_auditor(tmp_path) -> None:
    app = create_app()
    container = build_container(
        _settings(tmp_path, env="prod"), chat=FakeChat(), embedder=None
    )
    container.store.save_user(User(id="admin", username="admin", role="admin"))
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        assert (
            client.get(
                "/api/v1/monitor/traces", headers={"X-FinRAG-User": "admin"}
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/monitor/traces", headers={"X-FinRAG-User": "bob"}
            ).status_code
            == 403
        )
        assert (
            client.get("/metrics", headers={"X-FinRAG-User": "bob"}).status_code == 403
        )
    container.store.close()
