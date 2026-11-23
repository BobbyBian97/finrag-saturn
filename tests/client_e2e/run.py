"""客户端黑盒测试编排器。

用法：
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py --no-live
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py --live-base http://127.0.0.1:9000
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py --e2e-env prod

隔离硬护栏（R4/T3）：
- 绝不触碰在产演示（127.0.0.1:8010）：任何通道端口与 --live-base 都先经
  ``support.assert_safe_base`` 校验，命中 8010/非 loopback 直接终止；
- 不再提供 --start-live：生产 API 是 finrag-api 容器（固定 8010 与
  /etc/finrag/app.env），从测试编排里拉起它会指向生产配置，一律改为自管
  隔离实例；
- 档位显式化：整包应用档位只认 ``--e2e-env`` 传参（默认 dev）；shell 继承
  的 FINRAG_E2E_ENV 一律忽略并在启动横幅提示——残留变量不能静默把隔离
  实例翻成 prod 档（prod 通道实例仍固定显式 env="prod"，见下）；
- 流程：重置 e2e 数据库 → 生成确定性语料 → 播种用户/授权 → 启动隔离 API
  （127.0.0.1:18011）→ 执行隔离全量用例 → 启动 prod 通道隔离实例
  （127.0.0.1:18012，共享 e2e SQLite，T0-3/T0-4 fail-closed 安全用例）→
  重启验证持久化 → 自管启动在线通道隔离实例（127.0.0.1:18010，独立 SQLite
  副本，语料快照取自隔离实例跑完状态；--live-base 可指向受控外部实例）→
  在线冒烟用例 → 生成 HTML/JSON 报告。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cases  # noqa: E402
import report  # noqa: E402
import support  # noqa: E402


def resolve_e2e_env(cli_value: str | None, environ: Mapping[str, str]) -> tuple[str, str | None]:
    """显式档位解析（纯函数，单测锚定 tests/test_e2e_guardrails.py）。

    返回 ``(生效档位, 被忽略的 FINRAG_E2E_ENV 残留值或 None)``：
    - 生效档位只来自 CLI 传参（``--e2e-env``），缺省 dev；
    - ``environ`` 中的 FINRAG_E2E_ENV **只用于提示已被忽略**，绝不参与
      档位决策——残留变量不能静默把隔离实例翻成 prod 档。
    """
    profile = support.normalize_e2e_env(cli_value)
    ignored = environ.get("FINRAG_E2E_ENV")
    return profile, ignored


def _reachable(base: str) -> bool:
    resp = support.http("GET", base.rstrip("/") + "/healthz", timeout=3)
    return bool(resp.ok)


def _pick_port(preferred: int, notes: list[str]) -> int:
    """固定隔离端口优先；被占用时退回随机空闲口（绝不使用生产端口）。"""
    if preferred in support.PRODUCTION_PORTS:
        raise RuntimeError(f"隔离端口配置错误：{preferred} 是在产演示端口")
    if not support._port_in_use(preferred):
        return preferred
    fallback = support._free_port()
    notes.append(f"固定隔离端口 {preferred} 已被占用，退回随机空闲端口 {fallback}")
    return fallback


def _maybe_reexec_venv() -> None:
    """优先使用项目虚拟环境，避免系统 Python 缺少依赖。"""
    venv_py = support.ROOT / ".venv" / "Scripts" / "python.exe"
    try:
        if not venv_py.exists():
            return
        current = Path(sys.executable).resolve()
        target = venv_py.resolve()
        if current == target:
            return
        os.execv(str(target), [str(target), str(Path(__file__).resolve()), *sys.argv[1:]])
    except OSError:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="FinRAG-Saturn 客户端黑盒测试")
    parser.add_argument(
        "--live-base",
        default=None,
        help="外部在线实例地址；必须 loopback 且非 8010。缺省时自管启动 127.0.0.1:18010 隔离实例",
    )
    parser.add_argument("--no-live", action="store_true", help="跳过在线实例测试")
    parser.add_argument(
        "--e2e-env",
        choices=support.E2E_ENV_PROFILES,
        default="dev",
        help=(
            "整包应用档位（显式传参才生效，默认 dev）：prod = 隔离/在线通道也按"
            " fail-closed 身份矩阵跑。shell 继承的 FINRAG_E2E_ENV 一律忽略"
        ),
    )
    args = parser.parse_args()

    # 档位显式化（P2 修复）：只认 --e2e-env；FINRAG_E2E_ENV 残留变量仅提示、
    # 绝不生效，避免 shell 环境静默把隔离实例翻成 prod 档。
    e2e_env, ignored_env = resolve_e2e_env(args.e2e_env, os.environ)

    notes: list[str] = []
    support.reset_environment()
    fixtures_payload = support.build_fixtures()
    support.prepare_database()
    fixtures: dict[str, Path] = fixtures_payload["paths"]
    notes.append(f"生成确定性测试语料 {len(fixtures)} 个文件：{support.FIXTURES}")
    notes.append("播种用户/授权：admin、alice(analyst/public)、bob(dept=risk/public+internal+sensitive)、auditor、frozen(disabled)")
    notes.append(
        "隔离护栏生效：e2e 仅连本机隔离实例（SQLite 单机栈，绝不连 PG/Qdrant/Meili/Valkey/MinIO）；"
        f"任何通道拒绝 8010（在产演示端口 {sorted(support.PRODUCTION_PORTS)}）"
    )
    if ignored_env is not None:
        notes.append(
            f"忽略 shell 继承的 FINRAG_E2E_ENV={ignored_env!r}：档位只认 --e2e-env 显式传参"
            f"（本次生效 {e2e_env}），残留变量不能静默翻转隔离实例档位"
        )
    notes.append(f"e2e 生效档位：{e2e_env}（--e2e-env 显式传参；prod 通道实例固定 env=prod）")

    external_live: str | None = None
    self_live = False
    if args.no_live:
        notes.append("按 --no-live 跳过在线实例测试")
    elif args.live_base:
        support.assert_safe_base(args.live_base)
        if _reachable(args.live_base):
            external_live = args.live_base
            notes.append(f"外部在线实例可达：{external_live}（护栏校验通过：loopback 且非 8010）")
        else:
            notes.append(f"外部在线实例不可达（{args.live_base}），跳过在线用例；隔离实例继续执行")
    else:
        self_live = True

    iso_port = _pick_port(support.ISO_PORT, notes)
    server = support.ApiServer(port=iso_port, env=e2e_env, log_name="api.out.log")
    notes.append(f"隔离实例：{server.base}（端口 {server.port}，独立 SQLite {support.DB_PATH}）")
    if self_live:
        notes.append(
            f"未指定 --live-base：在线通道将自管隔离实例 127.0.0.1:{support.LIVE_PORT}"
            f"（独立 SQLite 副本 {support.LIVE_DB_PATH}，语料快照取自隔离实例跑完状态）"
        )
    # 启动横幅：生效档位 + 隔离端口一览（8010 在产演示绝不触碰）。
    env_hint = (
        f"忽略 shell FINRAG_E2E_ENV={ignored_env!r}"
        if ignored_env is not None
        else "--e2e-env 未传，默认 dev"
    )
    print(
        f"生效档位：{e2e_env}（{env_hint}）；"
        f"隔离端口 iso={iso_port}/prod={support.PROD_PORT}/live={support.LIVE_PORT}"
        "（生产 8010 绝不触碰）"
    )
    print("启动隔离 API …")
    server.start()
    print(f"隔离 API 已就绪：{server.base}")

    suite = support.Suite(external_live, server.base)
    suite.state["fixtures"] = fixtures
    suite.state["source_text"] = fixtures_payload["source_text"]
    suite.setup_notes.extend(notes)

    # 管理端 Bearer 登录（T0-3 后管理面仅接受会话令牌）：
    # admin/auditor 正常登录；alice(analyst) 由 AUTH-05 现场验证 403 角色边界。
    for username in ("admin", "auditor"):
        login = suite.login(username, support.LOGIN_PASSWORD)
        if not login.ok or username not in suite.tokens:
            print(f"[ERROR] {username} 登录失败：HTTP {login.status} {login.text[:200]}")
            return 1
        notes.append(f"Bearer 登录成功：{username}（管理端会话令牌已缓存）")
    notes.append("alice(analyst) 刻意不登录：AUTH-05 验证其登录被 403 角色策略拒绝")

    started = time.time()
    prod_server: support.ApiServer | None = None
    live_server: support.ApiServer | None = None
    live_base_final: str | None = external_live
    try:
        cases.run_all(suite, fixtures, server)

        # T0-3/T0-4 prod 通道：fail-closed 身份 + API 面安全用例（共享同一 e2e
        # SQLite；此段固定显式 env="prod"，整包按 prod 跑则用 --e2e-env prod）。
        print("\n--- 安全（prod 通道）---")
        prod_port = _pick_port(support.PROD_PORT, notes)
        prod_server = support.ApiServer(port=prod_port, env="prod", log_name="api-prod.out.log")
        print(f"启动 prod 通道隔离 API …（端口 {prod_server.port}）")
        prod_server.start()
        notes.append(
            f"prod 通道隔离实例：{prod_server.base}（FINRAG_ENV=prod，共享 e2e SQLite，"
            "端口与在产 8010 物理分离）"
        )
        cases.run_security_prod(suite, prod_server.base)

        # 在线通道：缺省自管隔离实例（语料快照自隔离实例），--live-base 指向
        # 受控外部实例。放在全量隔离用例之后执行，使自管实例带上真实语料，
        # 在线清单/统计/问答/匿名隔离用例具备实际数据面。
        if self_live or external_live:
            print("\n--- 在线演示服务（隔离通道）---")
            if self_live:
                support.clone_database(support.DB_PATH, support.LIVE_DB_PATH)
                live_port = _pick_port(support.LIVE_PORT, notes)
                live_server = support.ApiServer(
                    port=live_port,
                    env=e2e_env,
                    db_path=support.LIVE_DB_PATH,
                    log_name="api-live.out.log",
                )
                print(f"启动自管在线通道隔离 API …（端口 {live_server.port}）")
                live_server.start()
                suite.live_base = live_server.base
                live_base_final = live_server.base
                notes.append(
                    f"自管在线通道实例：{live_server.base}（独立 SQLite 副本 "
                    f"{support.LIVE_DB_PATH}；绝不触碰 8010 在产演示）"
                )
            cases.run_live(suite)
    except KeyboardInterrupt:
        print("\n收到中断，停止测试并生成已完成的报告 …")
    finally:
        env = support.environment_info(live_base_final, server.base)
        env["e2e_env"] = e2e_env
        env["e2e_env_ignored_shell"] = ignored_env if ignored_env is not None else "(无残留)"
        env["chat_model"] = "qwen2.5-8k (Ollama OpenAI-compatible)"
        env["embedding"] = "disabled"
        env["rerank"] = "disabled"
        env["timeout_s"] = 120
        env["prod_base"] = prod_server.base if prod_server else "(未启动)"
        env["live_base_kind"] = (
            "self-managed isolated (18010)" if self_live else ("external" if external_live else "disabled")
        )
        log_tail = server.log_tail(80)
        server.stop()
        if prod_server is not None:
            prod_server.stop()
        if live_server is not None:
            live_server.stop()

    elapsed = time.time() - started
    paths = report.write_reports(
        suite.results,
        env,
        elapsed,
        setup_notes=notes,
        server_log_tail=log_tail,
    )
    counts = suite.counts()
    total = len(suite.results)
    print("\n================ 测试汇总 ================")
    print(f"用例总数：{total}，通过：{counts['PASS']}，失败：{counts['FAIL']}，"
          f"警告：{counts['WARN']}，错误：{counts['ERROR']}，跳过：{counts['SKIP']}")
    print(f"总耗时：{elapsed:.1f} s")
    print(f"HTML 报告：{paths['html']}")
    print(f"最新报告：{paths['latest']}")
    print(f"JSON 数据：{paths['json']}")
    failed = counts["FAIL"] + counts["ERROR"]
    print("结论：存在失败用例，请查看报告。" if failed else "结论：未发现失败用例。")
    return 1 if failed else 0


if __name__ == "__main__":
    _maybe_reexec_venv()
    raise SystemExit(main())
