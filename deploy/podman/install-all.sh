#!/usr/bin/env bash
# FinRAG-Saturn 一键安装（WSL Ubuntu-22.04 root，仓库根目录）：
#   bash deploy/podman/install-all.sh
# 顺序：构建镜像 -> 中间件 Quadlet -> 监控栈 -> 应用/边缘/隧道。
# 幂等可重跑；任何一步失败即停止（set -e）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "run as root inside WSL" >&2; exit 1; }

echo "== 1/4 build app + tunnel images =="
bash "$SCRIPT_DIR/build-app.sh"

echo "== 2/4 middleware Quadlets (pg/qdrant/meili/valkey/xinference + finrag-net) =="
bash "$SCRIPT_DIR/install-quadlets.sh"

echo "== 3/4 monitoring stack (prometheus/grafana/loki/promtail) =="
bash "$REPO_DIR/deploy/monitoring/install-monitoring.sh"

echo "== 4/4 app stack (minio/bridge/api/worker/qa/admin/caddy/tunnel) =="
bash "$SCRIPT_DIR/install-app.sh"

echo
echo "OK. Health checks:"
echo "  bash deploy/healthcheck.sh   # WSL 侧容器/端口检查"
echo "  powershell -File deploy/healthcheck.ps1   # Windows 侧网络/Ollama 检查"
