"""客户端黑盒测试编排器。

用法：
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py --no-live
    .venv\\Scripts\\python.exe tests\\client_e2e\\run.py --start-live

流程：重置 e2e 数据库 → 生成确定性语料 → 播种用户/授权 → 启动隔离 API →
执行在线冒烟 + 隔离全量用例 → 重启验证持久化 → 启动 prod 通道隔离实例
（T0-3/T0-4 fail-closed 安全用例）→ 生成 HTML/JSON 报告。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cases  # noqa: E402
import report  # noqa: E402
import support  # noqa: E402

DEFAULT_LIVE = support.DEFAULT_LIVE_BASE


def _reachable(base: str) -> bool:
    resp = support.http("GET", base.rstrip("/") + "/healthz", timeout=3)
    return bool(resp.ok)


def _start_live(base: str, notes: list[str]) -> bool:
    script = support.ROOT / "deploy" / "start-api.ps1"
    if not script.exists():
        notes.append("未找到 deploy/start-api.ps1，无法自动启动在线实例")
        return False
    notes.append("在线实例不可达，调用 deploy/start-api.ps1 尝试启动")
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            cwd=str(support.ROOT),
            check=False,
            timeout=90,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:  # noqa: BLE001 - startup issues are reported in the report
        notes.append(f"启动在线实例失败：{type(exc).__name__}: {exc}")
        return False
    deadline = time.time() + 60
    while time.time() < deadline:
        if _reachable(base):
            notes.append("在线实例已启动并通过健康检查")
            return True
        time.sleep(1)
    notes.append("在线实例启动后 60s 内未通过健康检查")
    return False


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
    parser.add_argument("--live-base", default=DEFAULT_LIVE, help="在线实例地址（默认 http://127.0.0.1:8010）")
    parser.add_argument("--no-live", action="store_true", help="跳过在线实例测试")
    parser.add_argument("--start-live", action="store_true", help="在线实例不可达时调用 deploy/start-api.ps1 启动")
    args = parser.parse_args()

    notes: list[str] = []
    support.reset_environment()
    fixtures_payload = support.build_fixtures()
    support.prepare_database()
    fixtures: dict[str, Path] = fixtures_payload["paths"]
    notes.append(f"生成确定性测试语料 {len(fixtures)} 个文件：{support.FIXTURES}")
    notes.append("播种用户/授权：admin、alice(analyst/public)、bob(dept=risk/public+internal+sensitive)、auditor、frozen(disabled)")

    live_base: str | None = None
    if args.no_live:
        notes.append("按 --no-live 跳过在线实例测试")
    else:
        if _reachable(args.live_base):
            live_base = args.live_base
            notes.append(f"在线实例可达：{live_base}")
        elif args.start_live and _start_live(args.live_base, notes):
            live_base = args.live_base
        else:
            notes.append(f"在线实例不可达（{args.live_base}），跳过在线用例；隔离实例继续执行")

    server = support.ApiServer()
    notes.append(f"隔离实例：{server.base}（端口 {server.port}，独立 SQLite {support.DB_PATH}）")
    print("启动隔离 API …")
    server.start()
    print(f"隔离 API 已就绪：{server.base}")

    suite = support.Suite(live_base, server.base)
    suite.state["fixtures"] = fixtures
    suite.state["source_text"] = fixtures_payload["source_text"]
    suite.setup_notes.extend(notes)

    started = time.time()
    prod_server: support.ApiServer | None = None
    try:
        cases.run_all(suite, fixtures, server)

        # T0-3/T0-4 prod 通道：fail-closed 身份 + API 面安全用例（共享同一 e2e
        # SQLite；FINRAG_E2E_ENV=prod 可整包按 prod 跑，默认仅此段走 prod）。
        print("\n--- 安全（prod 通道）---")
        prod_server = support.ApiServer(env="prod")
        print(f"启动 prod 通道隔离 API …（端口 {prod_server.port}）")
        prod_server.start()
        notes.append(f"prod 通道隔离实例：{prod_server.base}（FINRAG_ENV=prod，共享 e2e SQLite）")
        cases.run_security_prod(suite, prod_server.base)
    except KeyboardInterrupt:
        print("\n收到中断，停止测试并生成已完成的报告 …")
    finally:
        env = support.environment_info(live_base, server.base)
        env["chat_model"] = "qwen2.5-8k (Ollama OpenAI-compatible)"
        env["embedding"] = "disabled"
        env["rerank"] = "disabled"
        env["timeout_s"] = 120
        env["prod_base"] = prod_server.base if prod_server else "(未启动)"
        log_tail = server.log_tail(80)
        server.stop()
        if prod_server is not None:
            prod_server.stop()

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
