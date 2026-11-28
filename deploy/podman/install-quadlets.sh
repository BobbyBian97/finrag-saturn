#!/usr/bin/env bash
# FinRAG-Saturn T1 - idempotent installer for the Quadlet middleware stack.
#
# Run INSIDE the WSL2 Ubuntu-22.04 distro as root, from the repo root:
#   bash deploy/podman/install-quadlets.sh
#
# What it does (all steps safe to re-run):
#   0. Ensures the shared finrag-net network exists (units below reference it).
#   1. Reads the middleware secrets from
#      ../finrag-saturn-local/secrets/middleware/finrag-secrets.env (600).
#      When that file is absent it is seeded from /root/finrag-secrets.env
#      (legacy store) or, on a fresh machine, generated with openssl rand.
#      Existing values are REUSED as-is — re-runs never rotate secrets.
#      Pre-3b files missing QDRANT_API_KEY get the line appended, nothing else.
#   2. Creates podman secrets pg_password / meili_master_key /
#      valkey_password / qdrant_api_key if (and only if) they do not exist.
#   3. Installs the Quadlet units into /etc/containers/systemd/ and the
#      valkey/xinference wrappers into /etc/finrag/.
#   4. daemon-reload + start the services, then attaches any already-running
#      container to finrag-net with `podman network connect` (live cutover)
#      so app containers can reach it without a middleware restart.
#
# Rotating a secret: `podman secret rm <name>`, edit the line in
# $LOCAL_DIR/secrets/middleware/finrag-secrets.env (or remove it so a fresh
# one is generated), re-run this script, then `systemctl restart
# finrag-<name>.service`.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LOCAL_DIR="${FINRAG_LOCAL_DIR:-$REPO_DIR/../finrag-saturn-local}"
SECRETS_ENV="${FINRAG_MIDDLEWARE_SECRETS:-$LOCAL_DIR/secrets/middleware/finrag-secrets.env}"
LEGACY_SECRETS_ENV=/root/finrag-secrets.env
UNIT_DIR=/etc/containers/systemd
FINRAG_DIR=/etc/finrag

[ "$(id -u)" -eq 0 ] || { echo "run as root (WSL default user is root)" >&2; exit 1; }

# --- 0. shared network -------------------------------------------------------
if podman network inspect finrag-net >/dev/null 2>&1; then
    echo "[network] finrag-net exists - skip"
else
    podman network create finrag-net >/dev/null
    echo "[network] finrag-net created"
fi

# --- 1. secrets env ----------------------------------------------------------
if [ ! -f "$SECRETS_ENV" ] && [ -f "$LEGACY_SECRETS_ENV" ]; then
    install -d -m 700 "$(dirname "$SECRETS_ENV")"
    install -m 600 "$LEGACY_SECRETS_ENV" "$SECRETS_ENV"
    echo "[secrets] seeded $SECRETS_ENV from $LEGACY_SECRETS_ENV"
fi
if [ ! -f "$SECRETS_ENV" ]; then
    install -d -m 700 "$(dirname "$SECRETS_ENV")"
    umask 077
    {
        echo "# FinRAG-Saturn T1 middleware secrets (generated $(date -Is))"
        echo "# NEVER commit this file. Lives in finrag-saturn-local/secrets/middleware/."
        echo "PG_PASSWORD=$(openssl rand -hex 24)"
        echo "MEILI_MASTER_KEY=$(openssl rand -hex 32)"
        echo "VALKEY_PASSWORD=$(openssl rand -hex 24)"
        echo "QDRANT_API_KEY=$(openssl rand -hex 32)"
    } > "$SECRETS_ENV"
    echo "[secrets] generated new $SECRETS_ENV"
else
    echo "[secrets] reusing existing $SECRETS_ENV"
fi
# 3b 幂等补齐：3b 之前的旧文件缺 QDRANT_API_KEY 行——仅追加缺失行，
# 绝不触碰已有行（与「缺省才生成」语义一致，不轮换既有密钥）。
if ! grep -q '^QDRANT_API_KEY=' "$SECRETS_ENV"; then
    umask 077
    printf 'QDRANT_API_KEY=%s\n' "$(openssl rand -hex 32)" >> "$SECRETS_ENV"
    echo "[secrets] appended missing QDRANT_API_KEY (pre-3b file)"
fi
chmod 600 "$SECRETS_ENV"

# CRLF 容错：local 文件由 Windows 侧维护，读取前剥掉 \r。
# shellcheck disable=SC1090
. <(sed 's/\r$//' "$SECRETS_ENV")
for var in PG_PASSWORD MEILI_MASTER_KEY VALKEY_PASSWORD QDRANT_API_KEY; do
    [ -n "${!var:-}" ] || { echo "[secrets] $var missing in $SECRETS_ENV" >&2; exit 1; }
done

# --- 2. podman secrets (create only if absent) ------------------------------
ensure_secret() {
    local name="$1" value="$2"
    if podman secret inspect "$name" >/dev/null 2>&1; then
        echo "[secret] $name already exists - skip"
    else
        printf '%s' "$value" | podman secret create "$name" - >/dev/null
        echo "[secret] $name created"
    fi
}
ensure_secret pg_password "$PG_PASSWORD"
ensure_secret meili_master_key "$MEILI_MASTER_KEY"
ensure_secret valkey_password "$VALKEY_PASSWORD"
ensure_secret qdrant_api_key "$QDRANT_API_KEY"
unset PG_PASSWORD MEILI_MASTER_KEY VALKEY_PASSWORD QDRANT_API_KEY

# --- 3. install units + entrypoint wrappers ---------------------------------
install -d "$UNIT_DIR" "$FINRAG_DIR"
# finrag-xinference 的入口包装脚本从仓库绑定挂载，安装期渲染检出路径，
# 任意 clone 位置可用。
for f in finrag-pg.container finrag-qdrant.container finrag-meili.container \
         finrag-valkey.container finrag-xinference.container; do
    sed -e "s|__FINRAG_REPO_DIR__|${REPO_DIR}|g" \
        -e "s|__FINRAG_LOCAL_DIR__|${LOCAL_DIR}|g" \
        "$SCRIPT_DIR/$f" > "$UNIT_DIR/$f"
    chmod 644 "$UNIT_DIR/$f"
    echo "[units] installed $UNIT_DIR/$f"
done
install -m 755 "$SCRIPT_DIR/valkey-entrypoint.sh" "$FINRAG_DIR/valkey-entrypoint.sh"
install -m 755 "$SCRIPT_DIR/xinference-entry.sh" "$FINRAG_DIR/xinference-entry.sh"
echo "[units] installed $FINRAG_DIR/valkey-entrypoint.sh $FINRAG_DIR/xinference-entry.sh"

# --- 4. activate -------------------------------------------------------------
systemctl daemon-reload
for svc in finrag-pg finrag-qdrant finrag-meili finrag-valkey finrag-xinference; do
    # Quadlet's generator applies the [Install] section automatically, so the
    # services are already enabled for boot. Use restart (not start): a running
    # unit would otherwise keep the old container after its .container file
    # changed, making re-running the installer silently non-idempotent.
    systemctl restart "$svc.service"
    echo "[start] $svc.service"
    # Live cutover: a container started before Network=finrag-net was added
    # to its unit keeps running without the network. Attach it now so the
    # containerized app can resolve the DNS name without a DB restart.
    name="$svc"
    if podman container exists "$name" \
       && [ "$(podman inspect --format '{{.State.Running}}' "$name")" = "true" ] \
       && ! podman inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$name" \
            | grep -qw finrag-net; then
        podman network connect finrag-net "$name" >/dev/null 2>&1 \
            && echo "[network] attached $name to finrag-net" \
            || echo "[network] WARNING: failed to attach $name to finrag-net" >&2
    fi
done

echo
echo "OK. Verify with:"
echo "  podman ps --filter name=finrag-"
echo "  systemctl status finrag-pg finrag-qdrant finrag-meili finrag-valkey finrag-xinference --no-pager"
