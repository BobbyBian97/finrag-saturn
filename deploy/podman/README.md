# FinRAG-Saturn 容器化部署（Podman / Quadlet）

生产运行面以 WSL2 Ubuntu-22.04 内的 **rootful Podman 4.6.2 + systemd Quadlet**
为唯一编排层：中间件、应用、边缘代理、反向 SSH 隧道与监控共 **17 个容器**
全部由 systemd 单元管理。Windows 侧只保留：

- **原生 Ollama**（`127.0.0.1:11434`，模型推理不容器化）；
- **网络转发**（portproxy 8089/11434 + 防火墙，`deploy/network/setup-network.ps1`）；
- **登录自启任务**（`FinRAG-Saturn-Local`，最高权限，`deploy/start-local.ps1`）。

完整容器/镜像/卷/网络/secret/端口表见 **[INVENTORY.md](INVENTORY.md)**。

## 架构

```
公网浏览器 --https--> finrag.ai-bong.cn（腾讯云 nginx，TLS 终结）
                         └─ 127.0.0.1:8501 ── ssh -R ── finrag-tunnel
                                                       └─ finrag-caddy:8088
LAN 浏览器 --http--> Windows:8089 --portproxy--> WSL eth0:8089 --> finrag-caddy:8089

WSL rootful Podman（systemd Quadlet，开机自动恢复）：
  finrag-net:     finrag-{pg,qdrant,meili,valkey,xinference,minio,
                          api,worker,qa,admin,caddy,tunnel}
  host 网络:      finrag-ollama-bridge（socat 转发 Windows Ollama）
  finrag-monitor: finrag-{prometheus,grafana,loki,promtail}
Windows: Ollama 127.0.0.1:11434（原生）
```

应用容器统一走容器 DNS：`finrag-pg:5432`、`finrag-qdrant:6333`、
`finrag-meili:7700`、`finrag-valkey:6379`、`finrag-xinference:9997`、
`finrag-minio:9000`、`finrag-api:8010`、`finrag-qa:8501`、`finrag-admin:8502`、
`finrag-caddy:8088`；Ollama 经 `host.containers.internal:11434` →
`finrag-ollama-bridge`（host 网络 socat）→ Windows 网关 portproxy。

## 目录布局

| 路径 | 作用 |
|---|---|
| `Containerfile` / `.containerignore` | 应用镜像（API/worker/QA/admin 共用） |
| `deploy/container/Containerfile.tunnel` | 隧道镜像（alpine + openssh-client） |
| `deploy/container/entrypoint.sh` | 按 `FINRAG_SERVICE_NAME` 分派四类进程，日志 tee 到 `local/logs` |
| `deploy/container/tunnel-entry.sh` | 反向 SSH，指数退避重连；host/port/key 全来自 `/etc/finrag` |
| `deploy/container/ollama-bridge-entry.sh` | 解析默认网关并 socat 转发 11434 |
| `deploy/podman/*.container` | 全部 Quadlet 单元（渲染 `__FINRAG_*__` 占位符后安装） |
| `deploy/podman/build-app.sh` | 构建 `localhost/finrag-app:<ver>` 与 `finrag-tunnel:<ver>` |
| `deploy/podman/install-quadlets.sh` | 中间件单元 + `finrag-net` + podman secrets |
| `deploy/monitoring/install-monitoring.sh` | 监控栈 + `finrag-monitor` 网络 |
| `deploy/podman/install-app.sh` | MinIO/桥/应用/边缘/隧道 + `/etc/finrag/app.env` |
| `deploy/podman/install-all.sh` | 幂等一键安装（构建 → 中间件 → 监控 → 应用） |

运行时配置与密钥全部在仓库同级的 `finrag-saturn-local`（不入 git）：

- `config/.env`：唯一配置源；`config/tunnel.env`：隧道 host/port/user；
- `secrets/middleware/finrag-secrets.env`、`secrets/monitoring/…`、
  `secrets/tunnel/{id_key,known_hosts}`（600）；
- `logs/`：api/worker/qa/admin 标准输出（Promtail 只读采集）；
- `data/`：应用可写数据（drvfs 绑定挂载）。

## 安装（幂等）

前置：WSL2 Ubuntu-22.04 已装好 rootful Podman 4.6.2；`finrag-saturn-local`
已按迁移说明准备好 `config/.env` 与密钥；Windows 原生 Ollama 已运行。

```bash
# 仓库根目录、WSL 内 root：
bash deploy/podman/install-all.sh
```

国内网络构建镜像可注入镜像源（可选）：

```bash
PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian \
  bash deploy/podman/build-app.sh
```

`install-app.sh` 会先预拉 `docker.io/library/caddy:2.10-alpine`（Quadlet 自己
拉取会撞上 systemd 启动超时；慢链路可先经镜像站拉取并 `podman tag` 成同名）。
`install-all.sh` 不负责 Windows 侧网络与自启，首次还需在 Windows 管理员
PowerShell 执行一次：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1
```

该脚本登记**每用户登录任务** `FinRAG-Saturn-Local`（RunLevel Highest），
由 `deploy/start-local.ps1` 依次完成 WSL 保活、原生 Ollama、portproxy/防火墙
刷新（`deploy/network/setup-network.ps1`）、`systemctl start` 全部单元、
健康等待与 warmup。WSL 发行版按 Windows 用户注册，SYSTEM 任务看不到本用户
的发行版，故不使用 SYSTEM 计划任务（2026-11-23 实测）。

## 密钥与配置生成

- `install-quadlets.sh` 读取 `local/secrets/middleware/finrag-secrets.env`，
  **只补缺、不轮换**，创建 podman secrets `pg_password` / `meili_master_key` /
  `valkey_password` / `qdrant_api_key`。
- `install-monitoring.sh` 以同样语义管理 `gf_security_admin_password`。
- `install-app.sh` 从 `local/config/.env` 生成 `/etc/finrag/app.env`（600）：
  先去除 CRLF、`export` 前缀、行内注释与值引号，再把中间件端点改写为容器
  DNS、补 `FINRAG_ENV=prod` 等固定项，**原值原样带入，绝不重新生成口令/
  密钥**；隧道 env/私钥安装到 `/etc/finrag/tunnel*`（ext4 0600）；MinIO 的
  `minio_root_*` 取自 `.env`。
- `install-app.sh` 等待 `/healthz` 默认 **1200s**（5400rpm HDD 冷启实测
  17–41 分钟）；可用环境变量 `FINRAG_HEALTHZ_TIMEOUT`（秒）覆盖。
- 轮换口令/密钥：
  - **PostgreSQL**：`POSTGRES_PASSWORD_FILE` 只在 initdb 生效。必须先
    `podman exec finrag-pg psql -U finrag -d finrag -c "ALTER USER finrag WITH PASSWORD '<新口令>'"`，
    再同步更新 secrets 中的 `PG_PASSWORD` 与 `.env` 的 `FINRAG_PG_DSN`，重跑
    安装脚本并重启 API/worker；仅删 secret 重跑不会改变已初始化的角色口令。
  - **Grafana**：同理只在首次初始化生效；用
    `podman exec finrag-grafana grafana cli admin reset-admin-password <新口令>`。
  - **Meili / Valkey / Qdrant**：`podman secret rm <name>` → 更新 local 值 →
    重跑安装脚本 → 重启对应服务。
  - 删除 secrets 文件中的行**不会自动重建**（唯一例外是 Qdrant API key）；
    必须显式提供新值。

## 日常运维

```bash
# WSL 内 root：
bash deploy/healthcheck.sh
podman ps --filter name=finrag- --format '{{.Names}} {{.Status}}'
systemctl status finrag-* --no-pager
podman logs -f finrag-api
journalctl -u finrag-tunnel -n 100 --no-pager

# Windows（普通用户即可查询；网络刷新需管理员）：
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\healthcheck.ps1
```

单元均为 `Restart=always` + `[Install] WantedBy=multi-user.target`，
`systemctl is-enabled` 显示 `generated`（Quadlet 生成器负责开机自启）。
`finrag-api` 入口自动执行 `alembic upgrade head`；`finrag-worker` 仅在
`FINRAG_QUEUE_BACKEND=arq` 时由安装脚本启动。

## Quadlet 4.6 约束与已踩坑

- **无 `Entrypoint=` 键**（5.x 才有）：需要覆盖镜像入口时用
  `PodmanArgs=--entrypoint=...`（bridge 单元即如此，alpine/socat 自带
  `ENTRYPOINT ["socat"]`）。
- **`Mount=` 带裸 `ro` 段会 panic**：统一用 `Volume=...:ro` 短语法。
- **环境文件**：Quadlet 4.6 无 `EnvironmentFile=`，应用容器用
  `PodmanArgs=--env-file=/etc/finrag/app.env`。
- **网络单元**：不使用 `.network` 文件，由安装脚本 `podman network create`
  （`finrag-net`、`finrag-monitor`），单元以 `Network=` 引用。
- **镜像预拉取**：除 Caddy 外，升级任何镜像 tag 前先 `podman pull`，
  避免 systemd `TimeoutStartSec` 撞上慢速 registry。
- **drvfs 绑定挂载**权限位显示 777 属正常；应用以 uid 10001 写入
  `local/data`，隧道私钥必须放 ext4（`/etc/finrag/tunnel`）。
- **Xinference 冷启窗口**：容器 healthy ≠ rerank 模型就绪（重启后约 4–5 分钟
  自动恢复），演示前先确认 `/v1/models` 与一次 rerank 调用。

## 升级与回滚

1. 改仓库内对应 `Containerfile` / `.container`；
2. 重建镜像（`build-app.sh`）并按需重跑安装脚本；
3. `systemctl restart finrag-<name>.service`（Quadlet 只 start 不会重建已运行容器）。

回滚到 Windows 原生栈：保留 `local/archive/*.bundle` 与 local 配置原值，
停用相关单元后按历史提交恢复原生启动器；数据卷与应用数据（local/data）
不受单元重建影响。旧的无单元 MinIO 容器由 `install-app.sh` 检测移除，
**命名卷 `minio-data` 保留并沿用**。隧道同一时刻只允许一个客户端占用服务器
8501：切换前先停旧客户端。
