# FinRAG-Saturn T3 — 监控栈部署（Prometheus + Grafana + Loki + Promtail）

在 WSL2（Ubuntu-22.04，rootful Podman/Quadlet）拉起**全新**的观测栈，采集跑在
Windows 宿主机上的 FinRAG API（只读 `GET /metrics`）与 API/worker 日志。只新增
单元，不触碰既有 finrag-* T1 中间件与生产 API/worker 进程；不写 C 盘。

## 服务矩阵

| 服务 | 镜像（固定 tag） | 容器名 | 端口（仅回环） | 命名卷 | systemd 单元 |
|---|---|---|---|---|---|
| Prometheus | `docker.io/prom/prometheus:v3.1.0` | finrag-prometheus | 127.0.0.1:9090 | finrag-prometheus-data | finrag-prometheus.service |
| Grafana | `docker.io/grafana/grafana:11.5.2` | finrag-grafana | 127.0.0.1:3000 | finrag-grafana-data | finrag-grafana.service |
| Loki | `docker.io/grafana/loki:3.4.2` | finrag-loki | 127.0.0.1:3100 | finrag-loki-data | finrag-loki.service |
| Promtail | `docker.io/grafana/promtail:3.4.2` | finrag-promtail | 无 | finrag-promtail-positions | finrag-promtail.service |

四个容器挂在 `finrag-monitor` podman 网络上互相以容器名寻址；全部
`Restart=always`。Grafana 管理口令由安装脚本部署时随机生成（openssl），
经 podman secret `gf_security_admin_password` 注入（`type=env` 在
podman 4.6.2 实测**不**自动大写 secret 名，单元里用 `target=` 显式映射到
`GF_SECURITY_ADMIN_PASSWORD`），仓库与单元文件中无明文；权威存放 WSL
`/root/finrag-monitoring-secrets.env`（600），repo 侧副本 `data/t3/`
（git-ignored）。注意：口令只在 Grafana 首次初始化时生效——改口令需
`podman volume rm finrag-grafana-data` 后重启（全新栈无数据，代价可接受）。

## 安装（WSL 内 root）

```bash
bash /mnt/d/workspace/AI-RAGFinance/.wt/t3-observability/deploy/monitoring/install-monitoring.sh
```

部署期可覆盖（默认值见脚本头注释）：

- `API_TARGET`：Prometheus 抓取的 API 地址，默认 `<WSL 默认网关 IP>:8010`。
  安装脚本会先 `curl` 实测 `/metrics` 可达性；若被 Windows 防火墙拦截，
  **不改宿主机防火墙**，找实际可达地址后重跑：
  `API_TARGET=<ip>:8010 bash .../install-monitoring.sh`。
- `LOG_DIR`：Windows 侧日志目录（默认
  `/mnt/d/workspace/AI-RAGFinance/finrag-saturn/data`，即
  `deploy/start-api.ps1` / `deploy/start-worker.ps1` 落盘的
  `api.out.log / api.err.log / worker.out.log / worker.err.log`），
  只读挂载进 Promtail。若覆盖需同步改 `finrag-promtail.container` 的
  `Volume=` 左侧路径。

产物：`/etc/finrag/monitoring/`（prometheus.yml、promtail-config.yml、
loki-config.yml、grafana provisioning + dashboard）与
`/etc/containers/systemd/finrag-{prometheus,grafana,loki,promtail}.container`。

## 验证

```bash
# Prometheus 就绪 + API 目标 up（关键证据）
curl -s http://127.0.0.1:9090/-/ready
curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '"health":"[^"]*"'
# Grafana 健康（200）、数据源与仪表盘经 provisioning 自动装载
curl -s http://127.0.0.1:3000/api/health
curl -s http://127.0.0.1:3000/api/datasources | grep -o '"name":"[^"]*"'   # 匿名只读探测会 401，浏览器登录后可见
# Loki 就绪 + 最近日志可查（查询 API/worker stdout）
curl -s http://127.0.0.1:3100/ready
curl -sG 'http://127.0.0.1:3100/loki/api/v1/query_range' \
  --data-urlencode 'query={job="finrag-api"}' \
  --data-urlencode 'limit=5' | head -c 600
```

仪表盘：浏览器打开 `http://127.0.0.1:3000` → FinRAG 目录 →
「FinRAG-Saturn 全链路观测」（uid `finrag-overview`）。面板与真实指标名对齐：
API 请求量/延迟分位/错误率（`finrag_http_requests_total`、
`finrag_http_request_duration_seconds`、`finrag_http_errors_total`）、
在途与存活（`finrag_inflight_requests`、`up`）、问答拒答率/平均引用
（`finrag_qa_outcomes_total`、`finrag_qa_citations`）、接入速率与累计失败
（`finrag_ingest_total`）、接入阶段 P95 与链路阶段吞吐
（`finrag_span_duration_seconds{span=~"ingest\\..*"}`、`finrag_span_total`）。

## 已知边界

- **arq 队列后端**：`FINRAG_QUEUE_BACKEND=arq` 时接入在 worker 进程内执行，
  `finrag_ingest_total` / `ingest.*` span 记录在 worker 进程的注册表里，
  API 进程的 `/metrics` 看不到；默认 `queue_backend=local`（API 进程内串行）
  时全部可见。如需采集 worker 指标，需另给 worker 暴露采集端点（未在本期范围）。
- **WSL→宿主机 8010 抓取链路（已修复，最小安全多绑）**：`deploy/start-api.ps1`
  原以 `uvicorn --host 127.0.0.1` 启动，只有回环监听，WSL 经 NAT 网关访问
  `172.18.144.1:8010` 得到 connection refused（2026-11-20 实测：无监听而非
  防火墙拦截）。修复方案：`deploy/serve_api.py` 保持主监听
  `127.0.0.1:8010` 语义不变，额外对 `FINRAG_API_EXTRA_HOSTS`（`start-api.ps1`
  启动时自动探测 `vEthernet (WSL)` 网卡的宿主侧 IPv4，`-NoMonitorBind` 可跳过）
  逐个尝试 bind，失败仅告警、不影响主监听；不监听 `0.0.0.0`、不改防火墙。
  实测（临时实例 18099，sqlite/local 全本地隔离，未连生产库，验证后已停止）：
  `curl 127.0.0.1:18099/metrics` 与 `curl 172.18.144.1:18099/metrics` 均 200，
  且 WSL 内直抓 `http://172.18.144.1:18099/metrics` 同样 200。生产 API 仍按
  隔离约束不重启——下次以合并代码经 `start-api.ps1` 重启后自动多绑，目标
  随之 up；在那之前 Prometheus 目标显示 DOWN 是预期部署形态而非故障。
- **监控关闭**：`FINRAG_MONITORING_ENABLE=false` 时 `/metrics` 404，目标在
  Prometheus 中即为 DOWN——显式信号而非故障。
- **stdout 日志轮转属运维职责**：应用内 `FINRAG_MONITORING_LOG_FILE` 通道已
  按大小轮转（RotatingFileHandler 50MB x 5）；但 Promtail 采集的
  `api.out.log / api.err.log` 是 `start-api.ps1` 对进程 stdout 的重定向，
  应用无法轮转外部重定向文件——长期运行需运维侧定期归档清理（或改用
  `FINRAG_MONITORING_LOG_FILE` 落盘并由 Promtail 直接采集该目录）。
- Promtail 有意不做行解析（dev 文本 / prod JSON 皆以原始行入 Loki，标签
  `job/source` 粗分），保证任何格式变化都不丢日志；prod JSON 行可在 Loki
  中全文检索。访问日志 `user` 字段取自可伪造的 `X-FinRAG-User`，已做控制
  字符过滤 + 截断（单行有界），仅排障参考、不作身份凭据。
- 指标注册表为进程内环形缓冲，API 重启即清零；长期留存以 Prometheus
  抓取 + Grafana/Loki（均为 WSL 命名卷，D 盘 vhdx）为准。
