#!/usr/bin/env bash
# FinRAG-Saturn 应用栈安装（WSL Ubuntu-22.04 root，仓库根目录）：
#   bash deploy/podman/install-app.sh
#
# 职责（幂等）：
#   1. 从 finrag-saturn-local/config/.env 生成 /etc/finrag/app.env（600），
#      仅改写容器端点，不生成/轮换任何口令密钥；
#   2. 安装隧道配置与私钥到 /etc/finrag/tunnel（ext4 0600）；
#   3. 确保 podman secret minio_root_{user,password} 存在（值取自 .env）；
#   4. 确保 finrag-net 网络、下载类 unit 的镜像可用；
#   5. 移除旧的无单元 finrag-minio 容器（仅删容器，minio-data 卷保留）；
#   6. 渲染并安装应用/边缘/隧道/MinIO/Ollama 桥 Quadlet 单元并启动。
#
# 前提：已执行 deploy/podman/build-app.sh（localhost/finrag-app 与
# localhost/finrag-tunnel 镜像存在）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LOCAL_DIR="${FINRAG_LOCAL_DIR:-$REPO_DIR/../finrag-saturn-local}"
CONFIG_ENV="$LOCAL_DIR/config/.env"
TUNNEL_ENV_SRC="$LOCAL_DIR/config/tunnel.env"
TUNNEL_KEY_SRC="$LOCAL_DIR/secrets/tunnel/id_key"
TUNNEL_KNOWN_SRC="$LOCAL_DIR/secrets/tunnel/known_hosts"
UNIT_DIR=/etc/containers/systemd
FINRAG_DIR=/etc/finrag
VERSION="${FINRAG_APP_VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO_DIR/pyproject.toml" | head -n1 | tr -d '\r')}"

die() { echo "[install-app] FATAL: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root inside WSL"
[ -r "$CONFIG_ENV" ] || die "missing $CONFIG_ENV (see .env.example)"
[ -r "$TUNNEL_ENV_SRC" ] || die "missing $TUNNEL_ENV_SRC"
[ -r "$TUNNEL_KEY_SRC" ] || die "missing $TUNNEL_KEY_SRC"
[ -n "$VERSION" ] || die "cannot derive version from pyproject.toml"
podman image exists "localhost/finrag-app:${VERSION}" \
    || die "image localhost/finrag-app:${VERSION} missing; run deploy/podman/build-app.sh"
podman image exists "localhost/finrag-tunnel:${VERSION}" \
    || die "image localhost/finrag-tunnel:${VERSION} missing; run deploy/podman/build-app.sh"

# Quadlet pulls referenced images itself, but a slow registry then collides
# with the unit's TimeoutStartSec and systemd kills the start mid-pull.
# Pull Caddy here instead. On very slow links pre-pull via a domestic mirror:
#   podman pull <mirror>/library/caddy:2.10-alpine
#   podman tag  <mirror>/library/caddy:2.10-alpine docker.io/library/caddy:2.10-alpine
CADDY_IMAGE=docker.io/library/caddy:2.10-alpine
if ! podman image exists "$CADDY_IMAGE"; then
    echo "[image] pulling $CADDY_IMAGE (outside the systemd start timeout)"
    podman pull "$CADDY_IMAGE" \
        || die "cannot pull $CADDY_IMAGE; pre-pull via a mirror and tag it as $CADDY_IMAGE"
fi

# --- 1. finrag-net + app.env ------------------------------------------------
if podman network inspect finrag-net >/dev/null 2>&1; then
    echo "[network] finrag-net exists - skip"
else
    podman network create finrag-net >/dev/null
    echo "[network] finrag-net created"
fi

install -d -m 755 "$FINRAG_DIR" "$FINRAG_DIR/caddy" "$FINRAG_DIR/tunnel"
chmod 700 "$FINRAG_DIR/tunnel"

# 标准化 .env：去 CRLF/export 前缀/行内注释/值引号。Windows 编辑过的
# .env 若直接把 \r、注释或引号带进 DSN/app.env，会造成数据库名带 \r、
# podman --env-file 解析失败等只在部署时暴露的问题。
normalize_env() {
    # 单遍字符扫描：只在引号外把 " #" 当注释，避免 "S3cret #1" 被截断；
    # 同时处理 CRLF、export 前缀、值两端引号与未闭合引号（直接失败）。
    awk '
        BEGIN { sq = sprintf("%c", 39) }
        {
            line=$0
            sub(/\r$/, "", line)
            sub(/^[[:space:]]*export[[:space:]]+/, "", line)
            if (line ~ /^[[:space:]]*$/ || line ~ /^[[:space:]]*#/) next
            if (line !~ /^[A-Za-z_][A-Za-z0-9_]*=/) next
            eq=index(line,"=")
            key=substr(line,1,eq-1)
            val=substr(line,eq+1)
            out=""; quote=""
            for (i=1; i<=length(val); i++) {
                c=substr(val,i,1)
                if (quote != "") {
                    out=out c
                    if (c==quote) quote=""
                    continue
                }
                if (c=="\"" || c==sq) { quote=c; out=out c; continue }
                if (c=="#" && (i==1 || substr(val,i-1,1) ~ /[[:space:]]/)) break
                out=out c
            }
            if (quote != "") {
                print "unbalanced quote in " key > "/dev/stderr"
                exit 1
            }
            sub(/^[[:space:]]+/,"",out); sub(/[[:space:]]+$/,"",out)
            if ((out ~ /^".*"$/) || (out ~ ("^" sq ".*" sq "$"))) \
                out=substr(out,2,length(out)-2)
            print key "=" out
        }' "$1"
}

app_env_tmp="$(mktemp)"
normalized_env="$(mktemp)"
trap 'rm -f "$app_env_tmp" "$normalized_env"' EXIT
normalize_env "$CONFIG_ENV" > "$normalized_env" \
    || die "cannot normalize $CONFIG_ENV (unbalanced quotes?)"

pg_dsn="$(sed -n 's/^FINRAG_PG_DSN=//p' "$normalized_env" | head -n1)"
[ -n "$pg_dsn" ] || die "FINRAG_PG_DSN missing in $CONFIG_ENV"
pg_dsn="$(printf '%s' "$pg_dsn" | sed -E 's#@(127\.0\.0\.1|localhost)(:5432)?/#@finrag-pg:5432/#')"
case "$pg_dsn" in
    *@finrag-pg:5432/*) ;;
    *) die "cannot rewrite PG DSN host to finrag-pg (check FINRAG_PG_DSN)" ;;
esac

embedding_base_url="$(sed -n 's/^FINRAG_EMBEDDING_BASE_URL=//p' "$normalized_env" | head -n1)"
case "$embedding_base_url" in
    http://127.0.0.1*)
        embedding_base_url="http://host.containers.internal${embedding_base_url#http://127.0.0.1}"
        ;;
    http://localhost*)
        embedding_base_url="http://host.containers.internal${embedding_base_url#http://localhost}"
        ;;
esac

minio_user="$(sed -n 's/^FINRAG_STORAGE_ACCESS_KEY=//p' "$normalized_env" | head -n1)"
minio_pass="$(sed -n 's/^FINRAG_STORAGE_SECRET_KEY=//p' "$normalized_env" | head -n1)"
[ -n "$minio_user" ] && [ -n "$minio_pass" ] \
    || die "FINRAG_STORAGE_ACCESS_KEY/SECRET_KEY missing in $CONFIG_ENV"

awk -F= '
    /^FINRAG_(ENV|PG_DSN|QDRANT_URL|MEILI_URL|VALKEY_URL|RERANK_BASE_URL|EMBEDDING_BASE_URL|BASE_URL|STORAGE_ENDPOINT|DATA_DIR|UPLOAD_TEMP_DIR|API_BASE_URL|ASSETS_DIR)=/ { next }
    { print }
' "$normalized_env" > "$app_env_tmp"
{
    echo "FINRAG_ENV=prod"
    printf 'FINRAG_PG_DSN=%s\n' "$pg_dsn"
    echo "FINRAG_QDRANT_URL=http://finrag-qdrant:6333"
    echo "FINRAG_MEILI_URL=http://finrag-meili:7700"
    echo "FINRAG_VALKEY_URL=redis://finrag-valkey:6379/0"
    echo "FINRAG_RERANK_BASE_URL=http://finrag-xinference:9997/v1"
    echo "FINRAG_BASE_URL=http://host.containers.internal:11434/v1"
    if [ -n "$embedding_base_url" ]; then
        echo "FINRAG_EMBEDDING_BASE_URL=$embedding_base_url"
    fi
    echo "FINRAG_STORAGE_ENDPOINT=http://finrag-minio:9000"
    echo "FINRAG_DATA_DIR=/app/data"
    echo "FINRAG_UPLOAD_TEMP_DIR=/tmp/finrag"
    echo "FINRAG_API_BASE_URL=http://finrag-api:8010"
    echo "FINRAG_ASSETS_DIR=/app/assets/brand"
} >> "$app_env_tmp"
install -m 600 "$app_env_tmp" "$FINRAG_DIR/app.env"
echo "[config] installed $FINRAG_DIR/app.env (600; endpoints rewritten, secrets untouched)"

# --- 2. tunnel env + key (ext4, 0600) ---------------------------------------
install -m 600 "$TUNNEL_ENV_SRC" "$FINRAG_DIR/tunnel.env"
install -m 600 "$TUNNEL_KEY_SRC" "$FINRAG_DIR/tunnel/id_key"
if [ -s "$TUNNEL_KNOWN_SRC" ]; then
    install -m 600 "$TUNNEL_KNOWN_SRC" "$FINRAG_DIR/tunnel/known_hosts"
else
    (
        set -a
        # shellcheck disable=SC1090
        . "$TUNNEL_ENV_SRC"
        set +a
        ssh-keyscan -p "$FINRAG_TUNNEL_PORT" "$FINRAG_TUNNEL_HOST" \
            > "$FINRAG_DIR/tunnel/known_hosts" 2>/dev/null
    )
    [ -s "$FINRAG_DIR/tunnel/known_hosts" ] \
        || die "known_hosts missing and ssh-keyscan failed for tunnel host"
    chmod 600 "$FINRAG_DIR/tunnel/known_hosts"
fi
echo "[config] installed tunnel env/key/known_hosts under $FINRAG_DIR/tunnel"

install -m 644 "$REPO_DIR/deploy/caddy/Caddyfile" "$FINRAG_DIR/caddy/Caddyfile"
echo "[config] installed $FINRAG_DIR/caddy/Caddyfile"

# --- 3. MinIO secrets (reuse values; create only when absent) ---------------
ensure_secret() {
    local name="$1" value="$2"
    if podman secret inspect "$name" >/dev/null 2>&1; then
        echo "[secret] $name already exists - skip"
    else
        printf '%s' "$value" | podman secret create "$name" - >/dev/null
        echo "[secret] $name created"
    fi
}
ensure_secret minio_root_user "$minio_user"
ensure_secret minio_root_password "$minio_pass"
unset minio_user minio_pass

# --- 4. legacy unmanaged MinIO container ------------------------------------
if podman container exists finrag-minio \
   && [ ! -f "$UNIT_DIR/finrag-minio.container" ]; then
    podman volume inspect minio-data >/dev/null 2>&1 \
        || die "legacy finrag-minio exists but volume minio-data is missing; refusing to remove"
    echo "[minio] removing legacy unmanaged container finrag-minio (volume minio-data preserved)"
    podman rm -f finrag-minio >/dev/null
fi

# --- 5. render + install units ---------------------------------------------
install -d "$UNIT_DIR"
render_unit() {
    local f="$1"
    sed -e "s|__FINRAG_VERSION__|${VERSION}|g" \
        -e "s|__FINRAG_LOCAL_DIR__|${LOCAL_DIR}|g" \
        -e "s|__FINRAG_REPO_DIR__|${REPO_DIR}|g" \
        "$SCRIPT_DIR/$f" > "$UNIT_DIR/$f"
    chmod 644 "$UNIT_DIR/$f"
    echo "[units] installed $UNIT_DIR/$f"
}
for f in finrag-minio.container finrag-ollama-bridge.container \
         finrag-api.container finrag-worker.container finrag-qa.container \
         finrag-admin.container finrag-caddy.container finrag-tunnel.container; do
    render_unit "$f"
done
mkdir -p "$LOCAL_DIR/logs" "$LOCAL_DIR/data"
systemctl daemon-reload

# --- 6. start in dependency order ------------------------------------------
systemctl restart finrag-minio.service finrag-ollama-bridge.service
echo "[start] finrag-minio, finrag-ollama-bridge"

systemctl restart finrag-api.service
echo "[start] finrag-api (alembic upgrade head -> uvicorn); waiting for /healthz ..."
# 冷启（5400rpm HDD）实测 17–41 分钟；180s 会在正常冷启时误报失败。
# 可用 FINRAG_HEALTHZ_TIMEOUT 覆盖（秒），默认 1200。
healthz_timeout="${FINRAG_HEALTHZ_TIMEOUT:-1200}"
ready=0
for _ in $(seq 1 $((healthz_timeout / 2))); do
    if curl -fsS --max-time 2 http://127.0.0.1:8010/healthz >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
[ "$ready" -eq 1 ] || die "finrag-api /healthz not ready after ${healthz_timeout}s; inspect: podman logs finrag-api"
echo "[start] finrag-api ready"

queue_backend="$(sed -n 's/^FINRAG_QUEUE_BACKEND=//p' "$FINRAG_DIR/app.env" | tail -n1)"
if [ "${queue_backend:-local}" = "arq" ]; then
    systemctl restart finrag-worker.service
    echo "[start] finrag-worker (arq)"
else
    echo "[start] queue backend=${queue_backend:-local}; worker not started"
fi

systemctl restart finrag-qa.service finrag-admin.service
echo "[start] finrag-qa, finrag-admin"
systemctl restart finrag-caddy.service
echo "[start] finrag-caddy"
systemctl restart finrag-tunnel.service
echo "[start] finrag-tunnel"

echo
echo "OK. Verify:"
echo "  podman ps --filter name=finrag- --format '{{.Names}} {{.Status}}'"
echo "  curl -fsS http://127.0.0.1:8010/healthz"
echo "  curl -fsS http://127.0.0.1:8088/_stcore/health"
echo "  curl -fsS http://127.0.0.1:8089/"
