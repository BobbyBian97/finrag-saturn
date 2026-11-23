#!/usr/bin/env bash
# FinRAG-Saturn 容器栈健康检查（WSL Ubuntu-22.04 root 内运行）：
#   bash deploy/healthcheck.sh
# 只读检查：17 个 systemd 单元 / 容器状态 + 本地 HTTP 探针。
# 退出码：0 = 全部必需项 PASS；1 = 有 FAIL。
set -uo pipefail

fail=0
pass() { printf '  [PASS] %s\n' "$*"; }
warn() { printf '  [WARN] %s\n' "$*"; }
bad()  { printf '  [FAIL] %s\n' "$*"; fail=1; }

echo "== systemd units =="
units="finrag-pg finrag-qdrant finrag-meili finrag-valkey finrag-xinference
       finrag-minio finrag-ollama-bridge finrag-api finrag-worker
       finrag-qa finrag-admin finrag-caddy finrag-tunnel
       finrag-prometheus finrag-grafana finrag-loki finrag-promtail"
# worker 仅在队列后端为 arq 时需要运行
queue_backend="$(sed -n 's/^FINRAG_QUEUE_BACKEND=//p' /etc/finrag/app.env 2>/dev/null | tail -n1)"
for u in $units; do
    state="$(systemctl is-active "$u.service" 2>/dev/null || true)"
    if [ "$state" = "active" ]; then
        pass "$u.service active"
    elif [ "$u" = "finrag-worker" ] && [ "${queue_backend:-local}" != "arq" ]; then
        warn "$u.service inactive (queue backend=${queue_backend:-local})"
    else
        bad "$u.service state=${state:-unknown}"
    fi
done

echo "== containers =="
for u in $units; do
    running="$(podman inspect --format '{{.State.Running}}' "$u" 2>/dev/null || true)"
    status="$(podman inspect --format '{{.State.Status}}' "$u" 2>/dev/null || true)"
    if [ -z "$status" ]; then
        bad "$u container missing"
    elif [ "$running" = "true" ]; then
        pass "$u $status"
    elif [ "$u" = "finrag-worker" ] && [ "${queue_backend:-local}" != "arq" ]; then
        warn "$u $status (queue backend=${queue_backend:-local})"
    else
        bad "$u $status"
    fi
done

echo "== local HTTP probes =="
probe() {
    local name="$1" url="$2" required="${3:-yes}"
    if curl -fsS --max-time 5 "$url" >/dev/null 2>&1; then
        pass "$name $url"
    elif [ "$required" = "yes" ]; then
        bad "$name $url unreachable"
    else
        warn "$name $url unreachable (optional)"
    fi
}
probe "api"           http://127.0.0.1:8010/healthz
probe "public edge"   http://127.0.0.1:8088/_stcore/health
probe "admin edge"    http://127.0.0.1:8089/
probe "prometheus"    http://127.0.0.1:9090/-/ready
probe "grafana"       http://127.0.0.1:3000/api/health
probe "loki"          http://127.0.0.1:3100/ready

echo "== tunnel =="
if podman logs --since 5m finrag-tunnel 2>&1 | grep -qiE 'error|denied|failed'; then
    warn "tunnel log shows recent errors (inspect: podman logs finrag-tunnel)"
else
    pass "tunnel log clean (last 5m)"
fi

echo
if [ "$fail" -eq 0 ]; then
    echo "RESULT: PASS"
else
    echo "RESULT: FAIL (see [FAIL] lines above)"
fi
exit "$fail"
