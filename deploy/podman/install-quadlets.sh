#!/usr/bin/env bash
# FinRAG-Saturn T1 - idempotent installer for the Quadlet middleware stack.
#
# Run INSIDE the WSL2 Ubuntu-22.04 distro as root, from the repo root:
#   bash deploy/podman/install-quadlets.sh
#
# What it does (all steps safe to re-run):
#   1. Creates /root/finrag-secrets.env (mode 600) if missing, with freshly
#      generated random values (openssl rand). An existing file is REUSED
#      as-is, so re-runs never rotate secrets behind your back. Since 3b the
#      file also carries QDRANT_API_KEY (Qdrant bearer auth; pre-3b files
#      get the missing line appended idempotently, never rotating others).
#   2. Copies a host-side backup of the secrets env into the repo at
#      data/t1/finrag-secrets.env (repo .gitignore ignores the whole data/ dir).
#   3. Creates podman secrets pg_password / meili_master_key /
#      valkey_password / qdrant_api_key if (and only if) they do not
#      already exist.
#   4. Installs the Quadlet units into /etc/containers/systemd/ and the
#      valkey wrapper into /etc/finrag/.
#   5. daemon-reload + start the services.
#
# Rotating a secret: `podman secret rm <name>`, delete its line from
# /root/finrag-secrets.env (a fresh one will be generated), re-run this
# script, then `systemctl restart finrag-<name>.service`.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
SECRETS_ENV=/root/finrag-secrets.env
UNIT_DIR=/etc/containers/systemd
FINRAG_DIR=/etc/finrag
# Host-side copy inside the repo (git-ignored via data/ in .gitignore).
REPO_HOST_COPY_DIR="${REPO_HOST_COPY_DIR:-$SCRIPT_DIR/../../data/t1}"

[ "$(id -u)" -eq 0 ] || { echo "run as root (WSL default user is root)" >&2; exit 1; }

# --- 1. secrets env ---------------------------------------------------------
if [ ! -f "$SECRETS_ENV" ]; then
    umask 077
    {
        echo "# FinRAG-Saturn T1 middleware secrets (generated $(date -Is))"
        echo "# NEVER commit this file. The repo copy under data/t1/ is git-ignored."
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

# shellcheck disable=SC1090
. "$SECRETS_ENV"
for var in PG_PASSWORD MEILI_MASTER_KEY VALKEY_PASSWORD QDRANT_API_KEY; do
    [ -n "${!var:-}" ] || { echo "[secrets] $var missing in $SECRETS_ENV" >&2; exit 1; }
done

# --- 2. host-side copy inside repo (D-drive worktree; git-ignored) ----------
# NOTE: this directory sits on drvfs (/mnt/d). drvfs does not carry Unix
# modes unless the mount enables metadata, so the 600 below is cosmetic and
# `stat` will still report 644. Real protection for this copy is the NTFS
# ACL of the repo data dir; the authoritative secret store is the 600
# /root/finrag-secrets.env on ext4 (step 1). Do not treat the repo copy as
# a second secret vault.
mkdir -p "$REPO_HOST_COPY_DIR"
install -m 600 "$SECRETS_ENV" "$REPO_HOST_COPY_DIR/finrag-secrets.env"
echo "[secrets] host copy -> $REPO_HOST_COPY_DIR/finrag-secrets.env (drvfs: unix mode cosmetic; NTFS ACL applies)"

# --- 3. podman secrets (create only if absent) ------------------------------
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

# --- 4. install units + entrypoint wrapper -----------------------------------
install -d "$UNIT_DIR" "$FINRAG_DIR"
# WP-1 (2026-11-21): finrag-xinference carries no secret (loopback-only
# rerank inference); it joins the same idempotent install/start flow.
for f in finrag-pg.container finrag-qdrant.container finrag-meili.container finrag-valkey.container finrag-xinference.container; do
    if [ "$f" = "finrag-xinference.container" ]; then
        # The entrypoint wrapper is bind-mounted from the repo; render the
        # checkout path at install time so clones in any location work.
        sed "s|__FINRAG_REPO_DIR__|${REPO_DIR}|g" "$SCRIPT_DIR/$f" > "$UNIT_DIR/$f"
        chmod 644 "$UNIT_DIR/$f"
    else
        install -m 644 "$SCRIPT_DIR/$f" "$UNIT_DIR/$f"
    fi
    echo "[units] installed $UNIT_DIR/$f"
done
install -m 755 "$SCRIPT_DIR/valkey-entrypoint.sh" "$FINRAG_DIR/valkey-entrypoint.sh"
echo "[units] installed $FINRAG_DIR/valkey-entrypoint.sh"

# --- 5. activate -------------------------------------------------------------
systemctl daemon-reload
for svc in finrag-pg finrag-qdrant finrag-meili finrag-valkey finrag-xinference; do
    # Quadlet's generator applies the [Install] section automatically, so the
    # services are already enabled for boot; "start" is a no-op if running.
    systemctl start "$svc.service"
    echo "[start] $svc.service"
done

echo
echo "OK. Verify with:"
echo "  podman ps --filter name=finrag-"
echo "  systemctl status finrag-pg finrag-qdrant finrag-meili finrag-valkey finrag-xinference --no-pager"
