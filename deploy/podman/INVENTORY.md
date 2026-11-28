# FinRAG-Saturn 容器清单（Podman Quadlet）

> 本文件是生产运行面的唯一清单入口。所有单元由 WSL2 Ubuntu-22.04 内的
> rootful Podman 4.6.2 + systemd Quadlet 管理；Windows 侧只保留 Ollama
> 原生进程与网络转发任务。运行时配置/密钥全部位于
> `../finrag-saturn-local`（不入 git），单元安装与端点渲染见
> `install-all.sh`。

## 1. 总览

| 类别 | 数量 | 说明 |
|---|---|---|
| 容器 | 17 | 中间件 5 + 存储/桥 2 + 应用 4 + 边缘 2 + 监控 4 |
| 镜像 | 14 | 应用与隧道为本地构建（`localhost/finrag-*`） |
| 命名卷 | 10 | 9 个 `finrag-*` + 既有 `minio-data`（沿用，不删） |
| 网络 | 2 | `finrag-net`（业务）、`finrag-monitor`（监控） |
| podman secret | 7 | 单元内引用，明文仅存 local |

## 2. 容器清单

| # | 单元 / 容器 | 镜像 | 网络 | 发布端口（WSL） | 卷 | secret | 依赖 |
|---|---|---|---|---|---|---|---|
| 1 | `finrag-pg` | `postgres:17.2` | finrag-net | `127.0.0.1:5432` | `finrag-pg-data` | `pg_password` | — |
| 2 | `finrag-qdrant` | `qdrant/qdrant:v1.13.2` | finrag-net | `127.0.0.1:6333,6334` | `finrag-qdrant-data` | `qdrant_api_key` | — |
| 3 | `finrag-meili` | `getmeili/meilisearch:v1.15.0` | finrag-net | `127.0.0.1:7700` | `finrag-meili-data` | `meili_master_key` | — |
| 4 | `finrag-valkey` | `valkey/valkey:8.1.1` | finrag-net | `127.0.0.1:6379` | `finrag-valkey-data` | `valkey_password` | — |
| 5 | `finrag-xinference` | `xprobe/xinference:v4.2.0-cpu` | finrag-net | `127.0.0.1:9997` | `finrag-xinference-data` | — | — |
| 6 | `finrag-minio` | `bitnamilegacy/minio:latest` | finrag-net | 无 | `minio-data`（沿用） | `minio_root_user`, `minio_root_password` | — |
| 7 | `finrag-ollama-bridge` | `alpine/socat:latest` | host | `:11434`（宿主网络命名空间） | 入口脚本只读绑定 | — | Windows portproxy |
| 8 | `finrag-api` | `localhost/finrag-app:<ver>` | finrag-net | `127.0.0.1:8010` | local `data/`, `logs/` | —（app.env） | 1–7 |
| 9 | `finrag-worker` | `localhost/finrag-app:<ver>` | finrag-net | 无 | local `data/`, `logs/` | —（app.env） | 8（+1,4） |
| 10 | `finrag-qa` | `localhost/finrag-app:<ver>` | finrag-net | 无 | local `data/`, `logs/` | —（app.env） | 8 |
| 11 | `finrag-admin` | `localhost/finrag-app:<ver>` | finrag-net | 无 | local `data/`, `logs/` | —（app.env） | 8 |
| 12 | `finrag-caddy` | `caddy:2.10-alpine` | finrag-net | `127.0.0.1:8088`, `0.0.0.0:8089` | 无（Caddyfile 只读） | — | 8,10,11 |
| 13 | `finrag-tunnel` | `localhost/finrag-tunnel:<ver>` | finrag-net | 无（出站 SSH） | 隧道配置/私钥只读 | — | 12 |
| 14 | `finrag-prometheus` | `prom/prometheus:v3.1.0` | finrag-monitor + finrag-net | `127.0.0.1:9090` | `finrag-prometheus-data` | — | 8 |
| 15 | `finrag-grafana` | `grafana/grafana:11.5.2` | finrag-monitor | `127.0.0.1:3000` | `finrag-grafana-data` | `gf_security_admin_password` | 14,16 |
| 16 | `finrag-loki` | `grafana/loki:3.4.2` | finrag-monitor | `127.0.0.1:3100` | `finrag-loki-data` | — | — |
| 17 | `finrag-promtail` | `grafana/promtail:3.4.2` | finrag-monitor | 无 | `finrag-promtail-positions` + local `logs/` 只读 | — | 16 |

健康检查：`finrag-worker`（队列后端非 arq 时不运行）、
`finrag-tunnel`（SSH 常驻，无 HTTP 探针）、`finrag-promtail`（日志
shipper）与 `finrag-ollama-bridge`（socat 转发）无 `HealthCmd`；其余
容器均带健康检查，`systemctl status finrag-*` 可查看。

## 3. 镜像清单（14）

| 镜像 | 用途 | 来源 |
|---|---|---|
| `docker.io/library/postgres:17.2` | 关系库 | 上游 |
| `docker.io/qdrant/qdrant:v1.13.2` | 向量检索 | 上游 |
| `docker.io/getmeili/meilisearch:v1.15.0` | 全文检索 | 上游 |
| `docker.io/valkey/valkey:8.1.1` | 缓存/队列 | 上游 |
| `docker.io/xprobe/xinference:v4.2.0-cpu` | 重排推理 | 上游 |
| `docker.io/bitnamilegacy/minio:latest` | 对象存储 | 上游 |
| `docker.io/alpine/socat:latest` | Ollama 桥 | 上游 |
| `docker.io/library/caddy:2.10-alpine` | 边缘代理 | 上游 |
| `docker.io/prom/prometheus:v3.1.0` | 指标 | 上游 |
| `docker.io/grafana/grafana:11.5.2` | 看板 | 上游 |
| `docker.io/grafana/loki:3.4.2` | 日志存储 | 上游 |
| `docker.io/grafana/promtail:3.4.2` | 日志采集 | 上游 |
| `localhost/finrag-app:<ver>` | API/worker/QA/admin | `deploy/podman/build-app.sh` |
| `localhost/finrag-tunnel:<ver>` | 反向 SSH 隧道 | `deploy/podman/build-app.sh` |

## 4. 命名卷（10）

| 卷 | 挂载点 | 内容 |
|---|---|---|
| `finrag-pg-data` | `/var/lib/postgresql/data` | PostgreSQL 数据 |
| `finrag-qdrant-data` | `/qdrant/storage` | 向量集合 |
| `finrag-meili-data` | `/meili_data` | 全文索引 |
| `finrag-valkey-data` | `/data` | 缓存/队列持久化 |
| `finrag-xinference-data` | `/data/xinference` | 模型权重/注册表 |
| `minio-data` | `/bitnami/minio/data` | **既有卷，切换时绝不删除** |
| `finrag-prometheus-data` | `/prometheus` | TSDB |
| `finrag-grafana-data` | `/var/lib/grafana` | 看板状态 |
| `finrag-loki-data` | `/loki` | 日志块 |
| `finrag-promtail-positions` | `/positions` | 采集位点 |

所有卷位于 D 盘 WSL ext4.vhdx；应用可写数据走 `finrag-saturn-local/data`
绑定挂载（drvfs，NTFS ACL），日志走 `finrag-saturn-local/logs`。

## 5. 网络与 DNS

| 网络 | 成员 |
|---|---|
| `finrag-net` | 全部业务容器（1–14 中除监控专属外）+ `finrag-prometheus` |
| `finrag-monitor` | `finrag-prometheus` / `finrag-grafana` / `finrag-loki` / `finrag-promtail` |

容器间一律用 DNS 名：`finrag-pg:5432`、`finrag-qdrant:6333`、
`finrag-meili:7700`、`finrag-valkey:6379`、`finrag-xinference:9997`、
`finrag-minio:9000`、`finrag-api:8010`、`finrag-qa:8501`、
`finrag-admin:8502`、`finrag-caddy:8088`、`finrag-loki:3100`。

## 6. podman secret（7）

| secret | 消费方 | 值来源 |
|---|---|---|
| `pg_password` | finrag-pg | `local/secrets/middleware/finrag-secrets.env` |
| `qdrant_api_key` | finrag-qdrant | 同上 |
| `meili_master_key` | finrag-meili | 同上 |
| `valkey_password` | finrag-valkey | 同上 |
| `gf_security_admin_password` | finrag-grafana | `local/secrets/monitoring/…` |
| `minio_root_user` | finrag-minio | `local/config/.env` |
| `minio_root_password` | finrag-minio | `local/config/.env` |

安装脚本只在 secret 不存在时创建，**从不轮换**。

## 7. 端口与链路

| 层 | 监听 | 转发 / 用途 |
|---|---|---|
| WSL 回环 | `127.0.0.1:8010` | API（内部/健康检查/备份） |
| WSL 回环 | `127.0.0.1:8088` | 公网边缘（供隧道容器 `-R`） |
| WSL 全网卡 | `0.0.0.0:8089` | LAN 管理边缘（Windows portproxy + 防火墙限定 LAN） |
| WSL 回环 | `127.0.0.1:9090/3000/3100` | Prometheus/Grafana/Loki |
| WSL 回环 | `127.0.0.1:5432/6333/6334/7700/6379/9997` | 中间件运维端口 |
| Windows | portproxy `0.0.0.0:8089` → `<WSL-IP>:8089` | LAN 管理端（`deploy/network/setup-network.ps1`） |
| Windows | portproxy `<WSL vEthernet 网关>:11434` → `127.0.0.1:11434` | 容器→Ollama（防火墙限 WSL 子网） |
| 公网 | `https://finrag.ai-bong.cn`（腾讯云 TLS） | nginx → `127.0.0.1:8501` → 隧道 → `finrag-caddy:8088` |

## 8. 启动顺序

1. `finrag-pg` → `finrag-qdrant` → `finrag-meili` → `finrag-valkey` → `finrag-xinference`
   （`install-quadlets.sh`，含 finrag-net、podman secrets）
2. `finrag-loki` → `finrag-promtail` → `finrag-prometheus` → `finrag-grafana`
   （`deploy/monitoring/install-monitoring.sh`）
3. `finrag-minio` → `finrag-ollama-bridge` → `finrag-api`（含 alembic）→
   `finrag-worker`（arq 时）→ `finrag-qa` → `finrag-admin` → `finrag-caddy`
   → `finrag-tunnel`（`install-app.sh`）

一键：`bash deploy/podman/install-all.sh`（幂等）。

## 9. 常用命令（WSL root）

```bash
bash deploy/healthcheck.sh                                  # 汇总健康检查
podman ps --filter name=finrag- --format '{{.Names}} {{.Status}}'
systemctl status finrag-* --no-pager
podman logs -f finrag-api
journalctl -u finrag-tunnel -n 100 --no-pager
curl -fsS http://127.0.0.1:8010/healthz
curl -fsS http://127.0.0.1:8088/_stcore/health
curl -fsS http://127.0.0.1:8089/
```

## 10. 回滚要点

- 中间件数据全部在命名卷，应用数据在 `finrag-saturn-local/data`；
  任何单元重建都不影响数据。
- 旧的无单元 MinIO 容器由 `install-app.sh` 检测并移除，**卷 `minio-data`
  保留并沿用**；移除前会校验卷存在。
- 隧道同一时刻只能有一个客户端占用服务器 8501：先停旧 SSH 再启
  `finrag-tunnel`。
- 完整回滚到 Windows 原生栈：保留 `finrag-saturn-local` 原值与
  `local/archive/*.bundle`，停用对应 systemd 单元后按历史提交恢复
  原生启动器。
