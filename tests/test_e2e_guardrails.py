"""e2e 隔离护栏与档位解析单测（R4/T3 P2 修复锚定）。

覆盖 ``tests/client_e2e`` 的纯校验逻辑，不启动任何服务、不发真实网络请求：

- ``support.assert_safe_base``：live base 必须是 http(s)://loopback:<port>，
  命中 8010（在产演示端口）、非 loopback 主机、缺 scheme/端口、ftp:// 一律
  在运行前拒绝；
- ``support.ApiServer``：构造即拒生产端口；档位只认显式传参，shell 继承的
  FINRAG_E2E_ENV 被忽略（残留变量不能静默把隔离实例翻成 prod 档）；
- ``support.ApiServer.build_subprocess_env``：子进程环境钉死单机栈
  （SQLite/本地索引/本地队列/本地存储）、清空 FINRAG_ENV_FILE、worktree
  src 优先；``FINRAG_RATE_LIMIT_AUTH_CPM=2000`` 仅 e2e 子进程生效——生产
  默认 60 由 ``Settings`` 数据类默认值与 ``.env.example`` 双锚定，绝不随
  e2e 放宽而变化；
- ``run.resolve_e2e_env``：生效档位只来自 ``--e2e-env`` 显式传参，残留
  FINRAG_E2E_ENV 仅作提示、绝不参与档位决策。
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

# support.py 顶层 import requests：CI 里经 search extra（meilisearch）传递安装；
# 最小环境下优雅 skip 而非 import error。
pytest.importorskip("requests", reason="client_e2e/support.py 依赖 requests")

E2E_DIR = Path(__file__).resolve().parents[0] / "client_e2e"


def _load_module(stem: str) -> ModuleType:
    """按文件路径加载 client_e2e 下的模块（该目录不被 pytest 收集）。"""
    spec = importlib.util.spec_from_file_location(f"client_e2e_{stem}", E2E_DIR / f"{stem}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


support = _load_module("support")
run = _load_module("run")  # 传递加载 cases/report/support，仅用其纯函数 resolve_e2e_env

# 任意构造均不启动进程/不开端口；测试端口取 182xx，远离在产 8010 与 e2e 固定口。
_SAFE_TEST_PORT = 18201


class TestAssertSafeBase:
    @pytest.mark.parametrize(
        "base",
        [
            "http://127.0.0.1:18010",
            "http://localhost:18011",
            "https://127.0.0.1:18012",
            "http://[::1]:18013",
        ],
    )
    def test_accepts_loopback_http_with_port(self, base: str) -> None:
        assert support.assert_safe_base(base) is None

    @pytest.mark.parametrize("base", ["http://127.0.0.1:8010", "http://localhost:8010"])
    def test_rejects_production_port_8010(self, base: str) -> None:
        with pytest.raises(RuntimeError, match="8010"):
            support.assert_safe_base(base)

    def test_rejects_production_port_with_label_context(self) -> None:
        with pytest.raises(RuntimeError, match="在产演示"):
            support.assert_safe_base("http://127.0.0.1:8010", label="live-base")

    @pytest.mark.parametrize(
        "base",
        ["http://192.168.1.5:18010", "http://10.0.0.1:9000", "http://example.com:8080"],
    )
    def test_rejects_non_loopback_host(self, base: str) -> None:
        with pytest.raises(RuntimeError, match="loopback"):
            support.assert_safe_base(base)

    @pytest.mark.parametrize(
        "base",
        [
            "127.0.0.1:18010",           # 缺 scheme
            "http://127.0.0.1",           # 缺端口
            "http://127.0.0.1:notaport",  # 端口非数字
            "ftp://127.0.0.1:18010",     # 非 http(s) scheme
            "file:///etc/passwd",
            "",
        ],
    )
    def test_rejects_malformed_base(self, base: str) -> None:
        with pytest.raises(RuntimeError):
            support.assert_safe_base(base)


class TestApiServerPortGuard:
    def test_constructor_rejects_production_port(self) -> None:
        with pytest.raises(RuntimeError, match="8010"):
            support.ApiServer(port=8010)

    def test_constructor_accepts_isolated_port(self) -> None:
        server = support.ApiServer(port=_SAFE_TEST_PORT)
        assert server.port == _SAFE_TEST_PORT
        assert server.base == f"http://127.0.0.1:{_SAFE_TEST_PORT}"


class TestE2eEnvProfile:
    def test_shell_env_var_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """P2 修复锚定：残留 FINRAG_E2E_ENV 不能静默翻转隔离实例档位。"""
        monkeypatch.setenv("FINRAG_E2E_ENV", "prod")
        assert support.ApiServer(port=_SAFE_TEST_PORT).env == "dev"
        assert support.normalize_e2e_env(None) == "dev"

    def test_explicit_profile_is_honored(self) -> None:
        assert support.ApiServer(port=_SAFE_TEST_PORT, env="prod").env == "prod"
        assert support.ApiServer(port=_SAFE_TEST_PORT, env="dev").env == "dev"

    @pytest.mark.parametrize(
        "value,expected",
        [(None, "dev"), ("dev", "dev"), ("prod", "prod"), ("PROD", "prod"), (" dev ", "dev")],
    )
    def test_normalize_e2e_env(self, value: str | None, expected: str) -> None:
        assert support.normalize_e2e_env(value) == expected

    @pytest.mark.parametrize("value", ["production", "", "staging", "local", "dev,prod"])
    def test_normalize_rejects_unknown_profile(self, value: str) -> None:
        with pytest.raises(RuntimeError, match="档位"):
            support.normalize_e2e_env(value)

    def test_run_resolver_ignores_shell_env(self) -> None:
        profile, ignored = run.resolve_e2e_env("dev", {"FINRAG_E2E_ENV": "prod"})
        assert profile == "dev"  # 残留变量仅提示，不参与档位决策
        assert ignored == "prod"

    def test_run_resolver_explicit_prod(self) -> None:
        assert run.resolve_e2e_env("prod", {}) == ("prod", None)

    def test_run_resolver_default_dev_without_shell_var(self) -> None:
        assert run.resolve_e2e_env(None, {}) == ("dev", None)


class TestSubprocessEnvAnchors:
    def test_auth_cpm_relaxed_only_in_e2e_subprocess(self) -> None:
        """auth_cpm=2000 只写进 e2e 子进程环境，生产配置面不受影响。"""
        child = support.ApiServer(port=_SAFE_TEST_PORT).build_subprocess_env()
        assert child["FINRAG_RATE_LIMIT_AUTH_CPM"] == "2000"

    def test_production_auth_cpm_default_unchanged(self) -> None:
        """生产默认 60 双锚定：Settings 默认值 + .env.example 部署样例。"""
        from finrag_saturn.config import Settings

        assert Settings().rate_limit_auth_cpm == 60
        example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
        assert re.search(r"^FINRAG_RATE_LIMIT_AUTH_CPM=60$", example, re.MULTILINE)

    def test_anonymous_qpm_not_relaxed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """匿名 QPM 不放宽：SEC-06 匿名限流用例保持默认 10。"""
        monkeypatch.delenv("FINRAG_RATE_LIMIT_ANONYMOUS_QPM", raising=False)
        child = support.ApiServer(port=_SAFE_TEST_PORT).build_subprocess_env()
        assert "FINRAG_RATE_LIMIT_ANONYMOUS_QPM" not in child

    def test_child_env_pins_local_stack_and_worktree_src(self) -> None:
        server = support.ApiServer(port=_SAFE_TEST_PORT, env="prod", db_path=support.LIVE_DB_PATH)
        child = server.build_subprocess_env()
        assert child["FINRAG_ENV"] == "prod"                 # 显式档位传给子进程
        assert child["FINRAG_ENV_FILE"] == ""                # 击落主仓库 .env 泄入
        assert child["FINRAG_STORE_BACKEND"] == "sqlite"    # 绝不连生产 PG
        assert child["FINRAG_INDEX_BACKEND"] == "local"     # 绝不连 Qdrant/Meili
        assert child["FINRAG_QUEUE_BACKEND"] == "local"     # 绝不连 Valkey
        assert child["FINRAG_STORAGE_BACKEND"] == "local"   # 绝不连 MinIO
        assert child["FINRAG_EMBEDDING_ENABLE"] == "false"  # 不依赖 Ollama 向量
        assert child["FINRAG_RERANK_ENABLE"] == "false"
        assert child["FINRAG_DB_PATH"] == str(support.LIVE_DB_PATH)
        assert child["PYTHONPATH"] == str(support.ROOT / "src")  # worktree src 优先

    def test_child_env_never_carries_inherited_backend_flips(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """继承的分布式后端变量被子进程环境显式覆盖（不能把 e2e 指向生产栈）。"""
        for key, value in [
            ("FINRAG_STORE_BACKEND", "postgres"),
            ("FINRAG_INDEX_BACKEND", "distributed"),
            ("FINRAG_QUEUE_BACKEND", "arq"),
            ("FINRAG_STORAGE_BACKEND", "minio"),
            ("FINRAG_ENV_FILE", "C:/definitely/not/real/.env"),
        ]:
            monkeypatch.setenv(key, value)
        child = support.ApiServer(port=_SAFE_TEST_PORT).build_subprocess_env()
        assert child["FINRAG_STORE_BACKEND"] == "sqlite"
        assert child["FINRAG_INDEX_BACKEND"] == "local"
        assert child["FINRAG_QUEUE_BACKEND"] == "local"
        assert child["FINRAG_STORAGE_BACKEND"] == "local"
        assert child["FINRAG_ENV_FILE"] == ""


def test_e2e_ports_disjoint_from_production() -> None:
    """自管隔离端口与在产 8010 物理分离（常量锚定）。"""
    assert support.PRODUCTION_PORTS == frozenset({8010})
    for port in (support.LIVE_PORT, support.ISO_PORT, support.PROD_PORT):
        assert port not in support.PRODUCTION_PORTS
        assert 18010 <= port <= 18012
