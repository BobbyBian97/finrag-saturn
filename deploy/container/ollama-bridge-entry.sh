#!/bin/sh
# FinRAG-Saturn Ollama 桥（host 网络容器）：
# 解析 WSL 默认网关（Windows 宿主 vEthernet 地址），socat 监听 11434
# 转发到 <gateway>:11434（Windows 侧 portproxy -> 127.0.0.1:11434 Ollama）。
# 容器统一用 http://host.containers.internal:11434/v1 访问。
set -eu

hex=$(awk '$2 == "00000000" { print $3; exit }' /proc/net/route)
[ -n "${hex:-}" ] || { echo "[bridge] no default route in /proc/net/route" >&2; exit 1; }

# 小端 8 位十六进制：C0A80101 -> 192.168.1.1
b1=${hex#??????}
b2=${hex%??}
b2=${b2#????}
b3=${hex%????}
b3=${b3#??}
b4=${hex%??????}
gw="$((0x$b1)).$((0x$b2)).$((0x$b3)).$((0x$b4))"

echo "[bridge] $(date -Is) forwarding :11434 -> ${gw}:11434 (Windows Ollama)"
exec socat TCP-LISTEN:11434,fork,reuseaddr TCP:"${gw}":11434
