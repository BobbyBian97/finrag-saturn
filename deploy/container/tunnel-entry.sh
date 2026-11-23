#!/bin/sh
# FinRAG-Saturn 反向 SSH 隧道守护进程（容器版，行为对齐旧 Windows 守护脚本）：
# 指数退避重连（5s→300s，稳定 >=60s 后重置），只读挂载的本机配置：
#   /etc/finrag/tunnel.env   FINRAG_TUNNEL_{HOST,PORT,USER,REMOTE_PORT,LOCAL_TARGET,KEY,KNOWN_HOSTS}
#   /etc/finrag/tunnel/      id_key + known_hosts（安装期落盘，ext4 0600）
# 主机/端口/密钥名不进入仓库、镜像与环境清单。
set -eu

ENV_FILE="${FINRAG_TUNNEL_ENV:-/etc/finrag/tunnel.env}"
[ -r "$ENV_FILE" ] || { echo "tunnel env not readable: $ENV_FILE" >&2; exit 1; }
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

: "${FINRAG_TUNNEL_HOST:?FINRAG_TUNNEL_HOST missing}"
: "${FINRAG_TUNNEL_PORT:?FINRAG_TUNNEL_PORT missing}"
: "${FINRAG_TUNNEL_USER:?FINRAG_TUNNEL_USER missing}"
REMOTE_PORT="${FINRAG_TUNNEL_REMOTE_PORT:-8501}"
LOCAL_TARGET="${FINRAG_TUNNEL_LOCAL_TARGET:-finrag-caddy:8088}"
KEY="${FINRAG_TUNNEL_KEY:-/etc/finrag/tunnel/id_key}"
KNOWN_HOSTS="${FINRAG_TUNNEL_KNOWN_HOSTS:-/etc/finrag/tunnel/known_hosts}"

[ -r "$KEY" ] || { echo "tunnel key not readable: $KEY" >&2; exit 1; }
[ -s "$KNOWN_HOSTS" ] || { echo "known_hosts missing/empty: $KNOWN_HOSTS" >&2; exit 1; }

backoff=5
max_backoff=300
stable_seconds=60

echo "[tunnel] target ${FINRAG_TUNNEL_USER}@${FINRAG_TUNNEL_HOST}:${FINRAG_TUNNEL_PORT} remote=127.0.0.1:${REMOTE_PORT} -> ${LOCAL_TARGET}"

while :; do
    started=$(date +%s)
    echo "[tunnel] $(date -Is) connecting (local target ${LOCAL_TARGET})"
    if ssh -N -T \
        -o BatchMode=yes \
        -o ExitOnForwardFailure=yes \
        -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=3 \
        -o TCPKeepAlive=yes \
        -o ConnectTimeout=15 \
        -o ConnectionAttempts=3 \
        -o IdentitiesOnly=yes \
        -o StrictHostKeyChecking=yes \
        -o UserKnownHostsFile="$KNOWN_HOSTS" \
        -i "$KEY" \
        -p "$FINRAG_TUNNEL_PORT" \
        -R "127.0.0.1:${REMOTE_PORT}:${LOCAL_TARGET}" \
        "${FINRAG_TUNNEL_USER}@${FINRAG_TUNNEL_HOST}"; then
        code=0
    else
        code=$?
    fi
    held=$(( $(date +%s) - started ))
    if [ "$held" -ge "$stable_seconds" ]; then
        backoff=5
        echo "[tunnel] $(date -Is) exited (${code}) after ${held}s; backoff reset to ${backoff}s"
    else
        echo "[tunnel] $(date -Is) exited (${code}) after ${held}s; retry in ${backoff}s"
        backoff=$(( backoff * 2 ))
        [ "$backoff" -gt "$max_backoff" ] && backoff=$max_backoff
    fi
    sleep "$backoff"
done
