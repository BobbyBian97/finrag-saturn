#!/usr/bin/env bash
# FinRAG-Saturn 应用镜像构建（在 WSL Ubuntu-22.04 内以 root 运行，仓库根目录）：
#   bash deploy/podman/build-app.sh
# 产物：localhost/finrag-app:<version> 与 localhost/finrag-tunnel:<version>
#（同时打 latest）。国内网络可注入 PyPI 镜像：
#   PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple bash deploy/podman/build-app.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
VERSION="${FINRAG_APP_VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO_DIR/pyproject.toml" | head -n1 | tr -d '\r')}"
[ -n "$VERSION" ] || { echo "cannot derive version from pyproject.toml" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || { echo "run as root inside WSL" >&2; exit 1; }

echo "[build] finrag-app:${VERSION} (PIP_INDEX_URL=${PIP_INDEX_URL:-default}, DEBIAN_MIRROR=${DEBIAN_MIRROR:-default})"
podman build \
    ${PIP_INDEX_URL:+--build-arg "PIP_INDEX_URL=${PIP_INDEX_URL}"} \
    ${DEBIAN_MIRROR:+--build-arg "DEBIAN_MIRROR=${DEBIAN_MIRROR}"} \
    -f "$REPO_DIR/Containerfile" \
    -t "localhost/finrag-app:${VERSION}" \
    -t "localhost/finrag-app:latest" \
    "$REPO_DIR"

echo "[build] finrag-tunnel:${VERSION}"
podman build \
    -f "$REPO_DIR/deploy/container/Containerfile.tunnel" \
    -t "localhost/finrag-tunnel:${VERSION}" \
    -t "localhost/finrag-tunnel:latest" \
    "$REPO_DIR"

echo "[build] done: localhost/finrag-app:${VERSION}, localhost/finrag-tunnel:${VERSION}"
