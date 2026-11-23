#!/usr/bin/env bash
# FinRAG-Saturn T3 - idempotent installer for the monitoring stack
# (Prometheus / Grafana / Loki / Promtail). All steps safe to re-run.
#
# Run INSIDE the WSL2 Ubuntu-22.04 distro as root, from the repo root:
#   bash deploy/monitoring/install-monitoring.sh
#
# Deploy-time knobs (defaults in parentheses):
#   API_TARGET  (finrag-api:8010)
#               Prometheus 抓取的 FinRAG API 地址。API 已容器化并接入
#               finrag-net，Prometheus 同时加入 finrag-net，直接走容器 DNS。
#               安装期用 127.0.0.1:8010（API 容器发布的回环端口）探活；
#               首次安装时 API 可能尚未启动，显示 WARNING 属正常。
#   LOG_DIR     (<finrag-saturn-local>/logs)
#               容器化 api/worker/qa/admin 由 entrypoint tee 到本目录
#               （只读挂载给 Promtail）。覆盖时安装脚本会自动渲染
#               finrag-promtail 的 Volume= 左侧路径。
#
# Secrets: grafana admin password lives in
# ../finrag-saturn-local/secrets/monitoring/finrag-monitoring-secrets.env
# (600). When absent it is seeded from /root/finrag-monitoring-secrets.env
# or freshly generated (openssl rand) on a fresh machine; existing values
# are REUSED. No plaintext secret ever enters the repo or a unit file.
#
# Production isolation: this installer only ADDS new finrag-{prometheus,
# grafana, loki, promtail} units (new container names, loopback-only ports
# 9090/3000/3100, named volumes on the D-drive vhdx). The finrag-net
# middleware/app units are never touched.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LOCAL_DIR="${FINRAG_LOCAL_DIR:-$REPO_DIR/../finrag-saturn-local}"
MON_DIR=/etc/finrag/monitoring
UNIT_DIR=/etc/containers/systemd
SECRETS_ENV="${FINRAG_MONITORING_SECRETS:-$LOCAL_DIR/secrets/monitoring/finrag-monitoring-secrets.env}"
LEGACY_SECRETS_ENV=/root/finrag-monitoring-secrets.env

[ "$(id -u)" -eq 0 ] || { echo "run as root (WSL default user is root)" >&2; exit 1; }

# --- 1. shared networks ------------------------------------------------------
for net in finrag-monitor finrag-net; do
    if podman network inspect "$net" >/dev/null 2>&1; then
        echo "[network] $net exists - skip"
    else
        podman network create "$net" >/dev/null
        echo "[network] $net created"
    fi
done

# --- 2. resolve scrape target ------------------------------------------------
API_TARGET="${API_TARGET:-finrag-api:8010}"
LOG_DIR="${LOG_DIR:-$LOCAL_DIR/logs}"

echo "[target] probing http://127.0.0.1:8010/metrics (API loopback publish) ..."
if curl -fsS --max-time 5 "http://127.0.0.1:8010/metrics" >/dev/null 2>&1; then
    echo "[target] OK: /metrics reachable; Prometheus will scrape ${API_TARGET}"
else
    echo "[target] note: API /metrics not reachable yet; Prometheus will scrape" >&2
    echo "[target]   ${API_TARGET} and show DOWN until finrag-api is started." >&2
    echo "[target]   First install order (install-all.sh) runs this before the" >&2
    echo "[target]   app stack, so this is expected; re-run after install-app.sh" >&2
    echo "[target]   to verify the target turns UP." >&2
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
if [ ! -f "$SECRETS_ENV" ] && [ -f "$LEGACY_SECRETS_ENV" ]; then
    install -d -m 700 "$(dirname "$SECRETS_ENV")"
    install -m 600 "$LEGACY_SECRETS_ENV" "$SECRETS_ENV"
    echo "[secrets] seeded $SECRETS_ENV from $LEGACY_SECRETS_ENV"
fi
if [ ! -f "$SECRETS_ENV" ]; then
    install -d -m 700 "$(dirname "$SECRETS_ENV")"
    umask 077
    {
        echo "# FinRAG-Saturn T3 monitoring secrets (generated $(date -Is))"
        echo "# NEVER commit this file. Lives in finrag-saturn-local/secrets/monitoring/."
        echo "GF_SECURITY_ADMIN_PASSWORD=$(openssl rand -hex 16)"
    } > "$SECRETS_ENV"
    echo "[secrets] generated new $SECRETS_ENV"
else
    echo "[secrets] reusing existing $SECRETS_ENV"
fi
chmod 600 "$SECRETS_ENV"
# shellcheck disable=SC1090
. <(sed 's/\r$//' "$SECRETS_ENV")
[ -n "${GF_SECURITY_ADMIN_PASSWORD:-}" ] || {
    echo "[secrets] GF_SECURITY_ADMIN_PASSWORD missing in $SECRETS_ENV" >&2; exit 1; }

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
# restart (not start): a re-rendered unit (promtail log volume, Prometheus
# finrag-net membership) must recreate the container; on an active unit a
# plain start is a no-op and keeps the old network/config mounts.
systemctl daemon-reload
for svc in finrag-loki finrag-promtail finrag-prometheus finrag-grafana; do
    systemctl restart "$svc.service"
    echo "[restart] $svc.service"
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
