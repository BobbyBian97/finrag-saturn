#!/usr/bin/env bash
# FinRAG-Saturn 容器入口：按 FINRAG_SERVICE_NAME 分派 api / worker / qa / admin。
# 日志同时写 stdout（podman logs）和 /var/log/finrag/<service>.{out,err}.log
# （宿主 finrag-saturn-local/logs 只读挂载给 Promtail）。
set -euo pipefail

service="${FINRAG_SERVICE_NAME:?FINRAG_SERVICE_NAME is required (api|worker|qa|admin)}"
log_dir="${FINRAG_LOG_DIR:-/var/log/finrag}"
mkdir -p "$log_dir"

exec > >(tee -a "$log_dir/$service.out.log") \
     2> >(tee -a "$log_dir/$service.err.log" >&2)

cd /app
if [ -n "${FINRAG_UPLOAD_TEMP_DIR:-}" ]; then
  mkdir -p "$FINRAG_UPLOAD_TEMP_DIR"
fi
echo "[entrypoint] service=$service started at $(date -Is)"

case "$service" in
  api)
    # 迁移只由 API 入口执行一次；worker 在 API 之后启动（Quadlet After=）。
    alembic -c /app/alembic.ini upgrade head
    exec uvicorn finrag_saturn.api.app:create_app \
      --factory --host 0.0.0.0 --port 8010
    ;;
  worker)
    exec python -m finrag_saturn.worker
    ;;
  qa)
    exec streamlit run /app/src/finrag_saturn/ui/qa_app.py \
      --server.address 0.0.0.0 --server.port 8501 \
      --server.headless true --server.fileWatcherType none \
      --browser.gatherUsageStats false
    ;;
  admin)
    exec streamlit run /app/src/finrag_saturn/ui/admin_app.py \
      --server.address 0.0.0.0 --server.port 8502 \
      --server.headless true --server.fileWatcherType none \
      --browser.gatherUsageStats false
    ;;
  *)
    echo "[entrypoint] unknown FINRAG_SERVICE_NAME: $service" >&2
    exit 64
    ;;
esac
