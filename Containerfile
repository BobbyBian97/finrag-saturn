# FinRAG-Saturn 应用镜像（API / worker / QA / admin 共用）
#
# 构建（仓库根目录）：
#   podman build -f Containerfile -t localhost/finrag-app:0.2.0 .
# 国内网络可注入 PyPI / Debian 镜像：
#   podman build \
#     --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
#     --build-arg DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn \
#     ...
#
# 运行时由 FINRAG_SERVICE_NAME 分派（deploy/container/entrypoint.sh）：
#   api | worker | qa | admin
FROM docker.io/library/python:3.13-slim

ARG PIP_INDEX_URL=
ARG DEBIAN_MIRROR=

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    FINRAG_ASSETS_DIR=/app/assets/brand

# curl：健康检查与排障；libgomp1：numpy/onnx 运行库；tzdata：ZoneInfo。
RUN if [ -n "$DEBIAN_MIRROR" ]; then \
        mirror="${DEBIAN_MIRROR%/}"; \
        case "$mirror" in */debian) mirror="${mirror%/debian}";; esac; \
        sed -i "s|http://deb.debian.org|$mirror|g" \
            /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl libgomp1 procps tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# hatchling 构建元数据需要 README/src；源码参与 wheel 构建，故 COPY src
# 必须在 pip install 之前——源码变更会重装依赖，这是构建正确性的取舍。
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN if [ -n "$PIP_INDEX_URL" ]; then pip config set global.index-url "$PIP_INDEX_URL"; fi \
 && pip install --no-cache-dir ".[api,ui,pg,search,queue,minio]"

COPY assets ./assets
COPY .streamlit ./.streamlit
COPY alembic ./alembic
COPY alembic.ini ./
COPY deploy/container/entrypoint.sh /usr/local/bin/finrag-entrypoint.sh

RUN groupadd --gid 10001 finrag \
 && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/finrag \
        --shell /usr/sbin/nologin finrag \
 && chmod 0755 /usr/local/bin/finrag-entrypoint.sh \
 && mkdir -p /app/data /var/log/finrag \
 && chown -R finrag:finrag /app/data /var/log/finrag /home/finrag

USER 10001:10001

EXPOSE 8010 8501 8502
ENTRYPOINT ["/usr/local/bin/finrag-entrypoint.sh"]
