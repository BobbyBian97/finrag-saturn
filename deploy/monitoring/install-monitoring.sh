#!/usr/bin/env bash
# FinRAG-Saturn T3 - idempotent installer for the monitoring stack
# (Prometheus / Grafana / Loki / Promtail). All steps safe to re-run.
#
# Run INSIDE the WSL2 Ubuntu-22.04 distro as root, from the repo root:
#   bash deploy/monitoring/install-monitoring.sh
#
# Deploy-time knobs (defaults in parentheses):
#   API_TARGET  (<WSL default gateway IP>:8010)
#               Prometheus 抓取的 FinRAG API 地址。默认取 WSL 默认网关
#               （NAT 网段里 Windows 宿主机的地址）；若 Windows 防火墙拦截，
#               按约束不改宿主机防火墙——先用 curl 实测可达地址，再显式传入：
#                 API_TARGET=192.168.x.x:8010 bash .../install-monitoring.sh
#   LOG_DIR     (<repo>/data)
#               Windows 侧 API/worker 日志目录（只读挂载给 Promtail）。
#               覆盖时安装脚本会自动渲染 finrag-promtail 的 Volume= 左侧路径。
#
# Secrets: grafana admin password is freshly generated (openssl rand) into
# /root/finrag-monitoring-secrets.env (600) on first run and REUSED after;
# a host-side copy lands in the repo's git-ignored data/t3/ directory.
# No plaintext secret ever enters the repo or a unit file.
#
# Production isolation: this installer only ADDS new finrag-{prometheus,
# grafana, loki, promtail} units (new container names, loopback-only ports
# 9090/3000/3100, named volumes on the D-drive vhdx). The existing finrag-*
# T1 units and the Windows-side API/worker processes are never touched.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
MON_DIR=/etc/finrag/monitoring
UNIT_DIR=/etc/containers/systemd
SECRETS_ENV=/root/finrag-monitoring-secrets.env
# Host-side copy inside the repo (git-ignored via data/ in .gitignore).
REPO_HOST_COPY_DIR="${REPO_HOST_COPY_DIR:-$SCRIPT_DIR/../../data/t3}"

[ "$(id -u)" -eq 0 ] || { echo "run as root (WSL default user is root)" >&2; exit 1; }

# --- 1. shared network ------------------------------------------------------
if podman network inspect finrag-monitor >/dev/null 2>&1; then
    echo "[network] finrag-monitor exists - skip"
else
    podman network create finrag-monitor >/dev/null
    echo "[network] finrag-monitor created"
fi

# --- 2. resolve scrape target ------------------------------------------------
DEFAULT_GW="$(ip route show default | awk '{print $3; exit}')"
: "${DEFAULT_GW:?cannot detect WSL default gateway}"
API_TARGET="${API_TARGET:-${DEFAULT_GW}:8010}"
LOG_DIR="${LOG_DIR:-$REPO_DIR/data}"

echo "[target] probing http://${API_TARGET}/metrics ..."
if curl -fsS --max-time 5 "http://${API_TARGET}/metrics" >/dev/null 2>&1; then
    echo "[target] OK: /metrics reachable at ${API_TARGET}"
else
    echo "[target] WARNING: http://${API_TARGET}/metrics is NOT reachable right now." >&2
    echo "[target]   If blocked by the Windows firewall, DO NOT change it (constraint)." >&2
    echo "[target]   Find an actually reachable address and re-run with API_TARGET=<ip>:8010." >&2
    echo "[target]   Continuing the install anyway; the target will show DOWN in Prometheus until fixed." >&2
fi

# --- 3. render configs -------------------------------------------------------
install -d -m 755 "$MON_DIR" \
    "$MON_DIR/grafana/provisioning/datasources" \
    "$MON_DIR/grafana/provisioning/dashboards" \
    "$MON_DIR/grafana/dashboards"

sed "s|__FINRAG_API_TARGET__|${API_TARGET}|g" \
    "$SCRIPT_DIR/prometheus.yml.template" > "$MON_DIR/prometheus.yml"
sed "s|__FINRAG_LOG_DIR__|${LOG_DIR}|g" \
    "$SCRIPT_DIR/promtail-config.yml.template" > "$MON_DIR/promtail-config.yml"
echo "[config] rendered prometheus.yml (target=${API_TARGET})"
echo "[config] rendered promtail-config.yml (log dir=${LOG_DIR})"

install -m 644 "$SCRIPT_DIR/loki-config.yml" "$MON_DIR/loki-config.yml"
install -m 644 "$SCRIPT_DIR/grafana/provisioning/datasources/prometheus.yml" \
    "$MON_DIR/grafana/provisioning/datasources/prometheus.yml"
install -m 644 "$SCRIPT_DIR/grafana/provisioning/datasources/loki.yml" \
    "$MON_DIR/grafana/provisioning/datasources/loki.yml"
install -m 644 "$SCRIPT_DIR/grafana/provisioning/dashboards/finrag-provider.yml" \
    "$MON_DIR/grafana/provisioning/dashboards/finrag-provider.yml"
install -m 644 "$SCRIPT_DIR/grafana/dashboards/finrag-overview.json" \
    "$MON_DIR/grafana/dashboards/finrag-overview.json"
echo "[config] installed loki + grafana provisioning + dashboard"

# --- 4. grafana admin password secret ---------------------------------------
if [ ! -f "$SECRETS_ENV" ]; then
    umask 077
    {
        echo "# FinRAG-Saturn T3 monitoring secrets (generated $(date -Is))"
        echo "# NEVER commit this file. Repo copy under data/t3/ is git-ignored."
        echo "GF_SECURITY_ADMIN_PASSWORD=$(openssl rand -hex 16)"
    } > "$SECRETS_ENV"
    echo "[secrets] generated new $SECRETS_ENV"
else
    echo "[secrets] reusing existing $SECRETS_ENV"
fi
chmod 600 "$SECRETS_ENV"
. "$SECRETS_ENV"
[ -n "${GF_SECURITY_ADMIN_PASSWORD:-}" ] || {
    echo "[secrets] GF_SECURITY_ADMIN_PASSWORD missing in $SECRETS_ENV" >&2; exit 1; }

mkdir -p "$REPO_HOST_COPY_DIR"
install -m 600 "$SECRETS_ENV" "$REPO_HOST_COPY_DIR/finrag-monitoring-secrets.env"
echo "[secrets] host copy -> $REPO_HOST_COPY_DIR/finrag-monitoring-secrets.env (drvfs: NTFS ACL applies)"

# NOTE (podman 4.6.2 empirical): Secret=...,type=env keeps the secret name
# AS-IS (no uppercasing), so the grafana unit uses target= to map the
# lowercase secret name onto GF_SECURITY_ADMIN_PASSWORD.
if podman secret inspect gf_security_admin_password >/dev/null 2>&1; then
    echo "[secret] gf_security_admin_password already exists - skip"
else
    printf '%s' "$GF_SECURITY_ADMIN_PASSWORD" \
        | podman secret create gf_security_admin_password - >/dev/null
    echo "[secret] gf_security_admin_password created"
fi
unset GF_SECURITY_ADMIN_PASSWORD

# --- 5. install quadlet units ------------------------------------------------
for f in finrag-prometheus.container finrag-grafana.container \
         finrag-loki.container finrag-promtail.container; do
    if [ "$f" = "finrag-promtail.container" ]; then
        # Render the host log dir into the unit so clones in any location work.
        sed "s|__FINRAG_LOG_DIR__|${LOG_DIR}|g" "$SCRIPT_DIR/../podman/$f" > "$UNIT_DIR/$f"
        chmod 644 "$UNIT_DIR/$f"
    else
        install -m 644 "$SCRIPT_DIR/../podman/$f" "$UNIT_DIR/$f"
    fi
    echo "[units] installed $UNIT_DIR/$f"
done

# --- 6. activate -------------------------------------------------------------
systemctl daemon-reload
for svc in finrag-loki finrag-promtail finrag-prometheus finrag-grafana; do
    systemctl start "$svc.service"
    echo "[start] $svc.service"
done

# --- 7. verify ---------------------------------------------------------------
sleep 3
echo
echo "=== verification ==="
echo "--- prometheus /-/ready:"
curl -fsS --max-time 5 http://127.0.0.1:9090/-/ready || echo "PENDING"
echo
echo "--- prometheus targets (health column):"
curl -fsS --max-time 5 http://127.0.0.1:9090/api/v1/targets \
    | grep -o '"health":"[^"]*"' || true
echo
echo "--- grafana /api/health:"
curl -fsS --max-time 5 http://127.0.0.1:3000/api/health || echo "PENDING"
echo
echo "--- loki /ready:"
curl -fsS --max-time 5 http://127.0.0.1:3100/ready || echo "PENDING"
echo
echo
echo "OK. Grafana admin password: see $SECRETS_ENV (GF_SECURITY_ADMIN_PASSWORD)."
echo "Open http://127.0.0.1:3000 -> FinRAG folder -> 'FinRAG-Saturn 全链路观测'."
echo "Verify with:"
echo "  systemctl status finrag-loki finrag-promtail finrag-prometheus finrag-grafana --no-pager"
echo "  curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '\"health\":\"[^\"]*\"'"
