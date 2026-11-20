"""deploy/serve_api.py：多绑启动器的纯逻辑与「额外地址失败仅告警」降级路径。

生产 /metrics 抓取链路（T3）：主回环监听语义与原 uvicorn --host 一致，
FINRAG_API_EXTRA_HOSTS（WSL 网关 IP）失败绝不影响主监听。
"""
from __future__ import annotations

import pytest
from deploy.serve_api import _parse_extra_hosts, build_sockets


def test_parse_extra_hosts_dedup_and_primary_excluded() -> None:
    raw = " 127.0.0.1 , 172.18.144.1 ,, 172.18.144.1 , "
    assert _parse_extra_hosts(raw, "127.0.0.1") == ["172.18.144.1"]
    assert _parse_extra_hosts("", "127.0.0.1") == []


def test_build_sockets_primary_ok_extra_failure_warns(capsys) -> None:
    """主监听（回环 + 临时端口 0）成功；非本机地址 bind 失败仅 stderr 告警。"""
    sockets = build_sockets("127.0.0.1", 0, ["203.0.113.1"])
    try:
        assert len(sockets) == 1
        captured = capsys.readouterr()
        assert "WARN" in captured.err
        assert "203.0.113.1" in captured.err
        assert "unaffected" in captured.err
    finally:
        for sock in sockets:
            sock.close()


def test_build_sockets_primary_failure_raises() -> None:
    """主监听失败直接抛 OSError（等同原 uvicorn --host 语义，绝不降级）。"""
    with pytest.raises(OSError):
        build_sockets("203.0.113.1", 0, [])


def test_build_sockets_extra_success_is_kept() -> None:
    """额外地址 bind 成功（本机回环别名）则一并交付多绑。"""
    sockets = build_sockets("127.0.0.1", 0, ["127.0.0.2"])
    try:
        assert len(sockets) == 2
        hosts = {sock.getsockname()[0] for sock in sockets}
        assert hosts == {"127.0.0.1", "127.0.0.2"}
    finally:
        for sock in sockets:
            sock.close()
