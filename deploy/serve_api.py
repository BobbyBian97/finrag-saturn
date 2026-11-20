"""FinRAG-Saturn API 多绑启动器（生产 /metrics 抓取链路，T3 修复）。

背景：``deploy/start-api.ps1`` 原以 uvicorn ``--host 127.0.0.1`` 启动，
只有回环监听；WSL 侧 Prometheus 经 NAT 网关（vEthernet (WSL) 宿主 IP）
访问 ``127.0.0.1:8010`` 永远 connection refused → 抓取目标 DOWN。

本脚本实现**最小安全多绑**：
- 始终先绑主监听 ``--host 127.0.0.1 --port 8010``（语义与原 uvicorn 参数
  完全一致；主监听失败直接报错退出，绝不降级）。
- 额外对 ``FINRAG_API_EXTRA_HOSTS``（逗号分隔，来自 start-api.ps1 自动
  探测的 WSL 虚拟网卡 IP）逐个尝试 bind：**失败仅 stderr 告警**，不影响
  主回环监听继续服务；也不监听 0.0.0.0、不改防火墙。
- 应用仍经 uvicorn ``finrag_saturn.api.app:create_app``（factory）加载，
  其余 uvicorn 行为（日志、限流、监控中间件）不变。

用法：
    python deploy/serve_api.py                          # 127.0.0.1:8010
    FINRAG_API_EXTRA_HOSTS=172.18.144.1 python deploy/serve_api.py
    python deploy/serve_api.py --host 127.0.0.1 --port 18099   # 临时实例
"""
from __future__ import annotations

import argparse
import os
import socket
import sys

import uvicorn

APP_IMPORT = "finrag_saturn.api.app:create_app"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8010


def _parse_extra_hosts(raw: str, primary: str) -> list[str]:
    """逗号分隔去重；排除主监听地址（重复 bind 同地址必失败，无意义）。"""
    hosts: list[str] = []
    for item in (raw or "").split(","):
        host = item.strip()
        if not host or host == primary or host in hosts:
            continue
        hosts.append(host)
    return hosts


def _bind(host: str, port: int) -> socket.socket:
    """绑定单个监听地址（仅 bind；listen/非阻塞由 asyncio create_server 完成，
    与 uvicorn ``Config.bind_socket`` 的交付形态一致）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(True)
    return sock


def build_sockets(
    primary_host: str, port: int, extra_hosts: list[str]
) -> list[socket.socket]:
    """主回环 bind 失败直接抛（等同原 uvicorn --host 语义）；额外地址失败仅告警。"""
    sockets = [_bind(primary_host, port)]
    for host in extra_hosts:
        try:
            sockets.append(_bind(host, port))
        except OSError as exc:
            print(
                f"[serve_api] WARN: extra bind {host}:{port} failed ({exc}); "
                f"primary {primary_host}:{port} listener unaffected",
                file=sys.stderr,
            )
            continue
    return sockets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FinRAG-Saturn API 启动器（回环主监听 + 可选 WSL 网卡多绑）"
    )
    parser.add_argument(
        "--host", default=DEFAULT_HOST, help=f"主监听地址（默认 {DEFAULT_HOST}）"
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"主监听端口（默认 {DEFAULT_PORT}）"
    )
    parser.add_argument(
        "--extra-hosts",
        default=os.environ.get("FINRAG_API_EXTRA_HOSTS", ""),
        help="逗号分隔的额外监听地址（默认读 FINRAG_API_EXTRA_HOSTS 环境变量）",
    )
    args = parser.parse_args(argv)

    extra_hosts = _parse_extra_hosts(args.extra_hosts, args.host)
    config = uvicorn.Config(APP_IMPORT, factory=True, host=args.host, port=args.port)
    sockets = build_sockets(args.host, args.port, extra_hosts)
    bound = ", ".join(
        f"http://{sock.getsockname()[0]}:{sock.getsockname()[1]}" for sock in sockets
    )
    print(f"[serve_api] FinRAG-Saturn listening on {bound}", file=sys.stderr)

    server = uvicorn.Server(config)
    try:
        server.run(sockets=sockets)
    finally:
        for sock in sockets:
            sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
