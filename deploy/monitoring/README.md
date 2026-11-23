# FinRAG-Saturn T3 — 监控栈部署（Prometheus + Grafana + Loki + Promtail）

在 WSL2（Ubuntu-22.04，rootful Podman/Quadlet）运行观测栈，采集**容器化**
FinRAG API 的指标（`GET /metrics`）与 api/worker/qa/admin 四个应用容器的
标准输出。监控单元与业务单元同属产物、互不耦合：只新增
`finrag-{prometheus,grafana,loki,promtail}`，不改动 `finrag-net` 上的
中间件与应用单元；端口仅绑回环，数据落 WSL 命名卷，不写 C 盘。

## 服务矩阵

| 服务 | 镜像（固定 tag） | 容器名 | 端口（仅回环） | 命名卷 | systemd 单元 |
|---|---|---|---|---|---|
| Prometheus | `docker.io/prom/prometheus:v3.1.0` | finrag-prometheus | 127.0.0.1:9090 | finrag-prometheus-data | finrag-prometheus.service |
| Grafana | `docker.io/grafana/grafana:11.5.2` | finrag-grafana | 127.0.0.1:3000 | finrag-grafana-data | finrag-grafana.service |
| Loki | `docker.io/grafana/loki:3.4.2` | finrag-loki | 127.0.0.1:3100 | finrag-loki-data | finrag-loki.service |
| Promtail | `docker.io/grafana/promtail:3.4.2` | finrag-promtail | 无 | finrag-promtail-positions | finrag-promtail.service |

四个容器挂在 `finrag-monitor` 网络上互相以容器名寻址；Prometheus 额外加入
`finrag-net`，直接按容器 DNS 抓取 `finrag-api:8010`（不再经 Windows 宿主
端口）。全部 `Restart=always`。

Grafana 管理口令由安装脚本部署时随机生成（openssl），经 podman secret
`gf_security_admin_password` 注入（podman 4.6.2 实测 `type=env` **不**自动
大写 secret 名，单元里用 `target=` 显式映射到 `GF_SECURITY_ADMIN_PASSWORD`），
仓库与单元文件中无明文；权威存放
`finrag-saturn-local/secrets/monitoring/finrag-monitoring-secrets.env`（600）。
注意：口令只在 Grafana 首次初始化时生效——改口令需
`podman volume rm finrag-grafana-data` 后重启（全新栈无数据，代价可接受）。

## 安装（WSL 内 root）

```bash
# 在仓库根目录执行
bash deploy/monitoring/install-monitoring.sh
```

`install-all.sh` 会在中间件之后自动执行本脚本。部署期可覆盖：

- `API_TARGET`（默认 `finrag-api:8010`）：Prometheus 抓取目标。安装期用
  `127.0.0.1:8010`（API 容器回环发布端口）探活；首次安装时 API 可能尚未
  启动，显示 PENDING/WARNING 属正常，应用栈起来后目标自动 UP。
- `LOG_DIR`（默认 `<finrag-saturn-local>/logs`）：应用容器由 entrypoint
  tee 到该目录（只读挂载给 Promtail，采集 `api/worker/qa/admin` 四个 job）。
  覆盖时安装脚本会把实际路径渲染进 `finrag-promtail.container` 的
  `Volume=`，无需手改。

产物：`/etc/finrag/monitoring/`（prometheus.yml、promtail-config.yml、
loki-config.yml、grafana provisioning + dashboard）与
`/etc/containers/systemd/finrag-{prometheus,grafana,loki,promtail}.container`。
安装脚本以 `systemctl restart` 激活，确保重渲染后的单元（网络成员/日志卷）
真正重建容器。

## 验证

```bash
# Prometheus 就绪 + API 目标 up（关键证据）
curl -s http://127.0.0.1:9090/-/ready
curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '"health":"[^"]*"'
# Grafana 健康（200）、数据源与仪表盘经 provisioning 自动装载
curl -s http://127.0.0.1:3000/api/health
curl -s http://127.0.0.1:3000/api/datasources | grep -o '"name":"[^"]*"'   # 匿名只读探测会 401，浏览器登录后可见
# Loki 就绪 + 最近日志可查（api/worker/qa/admin 四个 job）
curl -s http://127.0.0.1:3100/ready
curl -s http://127.0.0.1:3100/loki/api/v1/label/job/values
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

- **arq 队列后端**：`FINRAG_QUEUE_BACKEND=arq` 时接入在 `finrag-worker`
  内执行，`finrag_ingest_total` / `ingest.*` span 记录在 worker 进程的
  注册表里，API 进程的 `/metrics` 看不到；默认 `queue_backend=local`
  （API 进程内串行）时全部可见。如需采集 worker 指标，需另行暴露采集端点
  （未在本期范围）。
- **监控关闭**：`FINRAG_MONITORING_ENABLE=false` 时 `/metrics` 404，目标在
  Prometheus 中即为 DOWN——显式信号而非故障。
- **日志轮转属运维职责**：entrypoint 对容器 stdout 的 tee 不做轮转
  （`RotatingFileHandler` 只覆盖应用内 `FINRAG_MONITORING_LOG_FILE` 通道，
  不覆盖外部重定向）；长期运行需定期归档清理 `local/logs`，或改用
  `FINRAG_MONITORING_LOG_FILE` 落盘并由 Promtail 直接采集该目录。
- Promtail 有意不做行解析（dev 文本 / prod JSON 皆以原始行入 Loki，标签
  `job/source` 粗分），保证任何格式变化都不丢日志；prod JSON 行可在 Loki
  中全文检索。访问日志 `user` 字段取自可伪造的 `X-FinRAG-User`，已做控制
  字符过滤 + 截断（单行有界），仅排障参考、不作身份凭据。
- 指标注册表为进程内环形缓冲，API 重启即清零；长期留存以 Prometheus
  抓取 + Grafana/Loki（均为 WSL 命名卷，D 盘 vhdx）为准。
