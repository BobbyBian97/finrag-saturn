# FinRAG-Saturn T1 — Podman/Quadlet 中间件底座

WSL2 (Ubuntu-22.04) + rootful Podman 4.6.2 上以 Quadlet（systemd 单元）方式拉起的
四个中间件容器。所有端口只绑 `127.0.0.1`，数据全部落在 WSL 命名卷（ext4.vhdx
位于 D 盘，`D:\wsl\ubuntu22.04\ext4.vhdx`），不触碰 C 盘。

## 服务矩阵

| 服务 | 镜像（固定精确 tag） | 容器名 | 端口 (host→container) | 命名卷 | systemd 单元 |
|---|---|---|---|---|---|
| PostgreSQL 17 | `docker.io/library/postgres:17.2` | finrag-pg | 127.0.0.1:5432→5432 | finrag-pg-data → /var/lib/postgresql/data | finrag-pg.service |
| Qdrant | `docker.io/qdrant/qdrant:v1.13.2` | finrag-qdrant | 127.0.0.1:6333→6333、6334→6334 | finrag-qdrant-data → /qdrant/storage | finrag-qdrant.service |
| Meilisearch | `docker.io/getmeili/meilisearch:v1.15.0` | finrag-meili | 127.0.0.1:7700→7700 | finrag-meili-data → /meili_data | finrag-meili.service |
| Valkey 8 | `docker.io/valkey/valkey:8.1.1` | finrag-valkey | 127.0.0.1:6379→6379 | finrag-valkey-data → /data | finrag-valkey.service |
| Xinference（rerank 推理，WP-1 新增 2026-11-21） | `docker.io/xprobe/xinference:v4.2.0-cpu` | finrag-xinference | 127.0.0.1:9997→9997 | finrag-xinference-data → /data/xinference（`XINFERENCE_HOME`） | finrag-xinference.service |

四个单元均为 `[Service] Restart=always`、`[Install] WantedBy=multi-user.target`，
`systemctl is-enabled` 显示 `generated`（Quadlet 生成器在每次 daemon-reload/开机时
自动应用 [Install] 段并建 symlink，`/run/systemd/generator/multi-user.target.wants/`）。

## Secrets（只列名字，值不入仓库）

| secret 名 | 用途 | 注入方式 |
|---|---|---|
| `pg_password` | POSTGRES_PASSWORD | 文件挂载 `/run/secrets/pg_password`，经 `POSTGRES_PASSWORD_FILE` 读取 |
| `meili_master_key` | MEILI_MASTER_KEY | `Secret=...,type=env`（podman 4.6.2 实测支持）直接注入环境变量 |
| `valkey_password` | requirepass | 文件挂载，由 entrypoint 包装脚本写成容器内 600 conf 后运行 |

值的存放：
- WSL 内 `/root/finrag-secrets.env`（600，安装脚本首次随机生成 `openssl rand -hex`）；
  这是唯一权威存储。
- 仓库 host 副本 `data/t1/finrag-secrets.env`（`.gitignore` 的 `data/` 已整目录忽略，
  `git check-ignore -v data/t1/finrag-secrets.env` 已验证）。该副本位于 drvfs
  (`/mnt/d`)，Unix 权限位不生效（`install -m 600` 后 `stat` 仍显示 644），
  实际保护依赖仓库 data 目录的 NTFS ACL；勿将其视为第二保险库。

**安全设计**：valkey 不用 `valkey-server --requirepass "$(cat ...)"`（密码会出现在
进程参数里，容器内 `ps` 可见），而是包装脚本把密码写进 `/tmp/finrag-valkey.conf`
（umask 077 + chown valkey，600）再 `setpriv` 降权运行；healthcheck 用
`REDISCLI_AUTH` 环境变量传密码。实测（valkey 8.1.1）：`valkey-cli` 只认
`REDISCLI_AUTH`，不认 `VALKEYCLI_AUTH`。

## 安装（幂等，可重复执行）

```bash
# 在 WSL 内以 root 执行：
bash /mnt/d/workspace/AI-RAGFinance/.wt/integration/deploy/podman/install-quadlets.sh
```

脚本步骤：读取/生成 `/root/finrag-secrets.env` → 留 repo 副本 → 缺失才创建 podman
secret（已存在则跳过，不会轮换）→ 复制各 `.container` 到
`/etc/containers/systemd/`、包装脚本到 `/etc/finrag/` → `daemon-reload` → start。

## 升级

1. 改仓库里对应 `.container`（如换镜像 tag、调参数）；
2. 重跑 `install-quadlets.sh`；
3. `systemctl restart finrag-<name>.service`（Quadlet 单元只 start 不会热更新已运行容器）。

升级镜像 tag 前建议先 `podman pull` 预取（避免 systemd 90s 启动超时；单元里已配
`TimeoutStartSec=300` 兜底）。

## 回滚

```bash
# 单个服务：
systemctl stop finrag-<name>.service
rm /etc/containers/systemd/finrag-<name>.container
systemctl daemon-reload   # 生成器随即撤销该单元
# 整栈：
rm /etc/containers/systemd/finrag-*.container && systemctl daemon-reload
```

命名卷与 podman secret 不受影响；确需清数据才 `podman volume rm finrag-<name>-data`。

## 镜像拉取路径（T1-3 实测结论）

按顺序尝试，2026-11-18 本机实测走到第 1 步即成功：

1. **直连 docker.io**：`podman pull docker.io/library/postgres:17.2` 等四个镜像全部
   直拉成功（registry-1.docker.io CDN 可达）。README 即按直连为默认路径。
2. **WSL 经宿主网关走 Clash**：`ip route show default | awk '{print $3}'` 取宿主 IP，
   `HTTPS_PROXY=http://<gw>:7890 podman pull ...`。要求 Clash 开启“允许局域网”；
   本次实测 Clash 7890 不可达（未开局域网），此路径当前不可用。
3. **镜像源**：安装 `registries.conf.example` 到
   `/etc/containers/registries.conf.d/999-finrag-mirrors.conf`（daocloud/nju/腾讯
   三镜像按序回退，详见该文件头注释）。本次未启用，仅留作 fallback。
4. **兜底 tar 导入**：Windows 侧代理下载镜像 tar 后 `podman load`（finrag-minio
   先例）。

## 健康检查设计（实测依据）

| 容器 | HealthCmd | 说明 |
|---|---|---|
| finrag-pg | `pg_isready -U finrag -d finrag` | 官方镜像自带 |
| finrag-qdrant | bash `/dev/tcp` 发 HTTP 探 `/readyz` | 镜像内**无 curl/wget/busybox**，仅 bash（已 `podman exec` 实证） |
| finrag-meili | `curl -sf http://localhost:7700/health` | 镜像自带 curl |
| finrag-valkey | `REDISCLI_AUTH=$(cat /run/secrets/valkey_password) valkey-cli ping` | 密码走环境变量，不进进程参数 |
| finrag-xinference | `curl -sf http://localhost:9997/v1/models` | 镜像自带 curl；**healthy 只代表服务在线，不代表模型已就绪**（见 WP-1 节） |

## 排障

```bash
podman ps --filter name=finrag-                      # 四容器应 Up (healthy)
systemctl status finrag-pg.service --no-pager
journalctl -u finrag-valkey.service -n 50 --no-pager
podman logs finrag-meili
podman inspect -f '{{.State.Health.Status}}' finrag-qdrant
MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-22.04 bash -lc '<命令>'   # 从 Windows 调
```

已踩的坑（podman 4.6.2 / Quadlet 特有，已在文件内注释）：
- Quadlet 无 `Entrypoint=` 键（5.x 才有）→ 包装脚本用 `Exec=` 传入，镜像自带
  docker-entrypoint.sh 会原样 exec 它；
- Quadlet `Mount=` 带**裸** `readonly`/`ro` 段会 panic（`index out of range`）→
  改用 `Volume=` 短语法 `:ro`；
- postgres 数据目录**不要**用 `/mnt/d` bind mount（drvfs 权限会初始化失败），
  命名卷即落 D 盘 vhdx；
- WSL 空闲约 60s 无客户端会自动关停发行版（对生产演示是风险，见下）。

## 实测证据（2026-11-18）

- 四容器 `podman ps` 全部 Up (healthy)；四单元 active、is-enabled=generated；
- PG `pg_isready` OK，TCP+secret 密码 `select 1` OK；Qdrant `/readyz` 200；
  Meili `/health` 200、带 key `/indexes` 200、不带 401；Valkey 密码 PONG、无密码拒绝；
- Windows 侧：`curl 127.0.0.1:6333/readyz`、`7700/health` 均 200；
  `Test-NetConnection 127.0.0.1 -Port 5432/6379` TcpTestSucceeded=True；
- 韧性：`systemctl restart finrag-pg` 后恢复 healthy 且数据可查；valkey
  stop/start 恢复；**WSL 冷启动后四服务随 systemd 自动拉起并 healthy**；
  `finrag-minio` / `maxkb`（restart=always、无 Quadlet 单元）在冷启动后由
  `podman-restart.service` 自动恢复——T1-6 断电演练实测 +177.5s/+187.1s 自动 Up，
  早前“需人工 podman start”的观察已推翻；
- 内存（稳态 cgroup 口径）：valkey 2.8M + pg 4.5M + qdrant 54M + meili 6.3M
  ≈ **68MB**（目标 ≤1.0GB，maxkb/minio 不计）；
- 落盘：镜像/卷均在 WSL ext4（`D:\wsl\ubuntu22.04\ext4.vhdx`，51GB），无 C 盘写入。

## 运维注意

- WSL2 发行版在最后一个 wsl.exe 客户端退出后约 60s 会关停 VM（实测：强杀 wsl.exe
  客户端 → VM 空闲关闭）。线上演示期间必须保持一个常驻 wsl 客户端：`deploy/start-local.ps1`
  会启动隐藏的 `sleep infinity` 保活进程，防止空闲关停。冷启动恢复路径已由
  `deploy/t1-power-drill.ps1 -Confirm` 演练验证：四核心服务随 systemd 自动拉起，
  `finrag-minio` / `maxkb` 由 `podman-restart.service` 自动恢复（中断窗口 139.4s，
  目标 ≤180s）；演练脚本仍保留 `podman start` 兜底以防单元退化。

## T3 监控栈（新增单元，独立网络）

`finrag-{prometheus,grafana,loki,promtail}` 四个 Quadlet 单元由
`deploy/monitoring/install-monitoring.sh` 安装到同目录，端口 9090/3000/3100
仅绑回环，数据落 WSL 命名卷，挂在独立的 `finrag-monitor` podman 网络上；
与上表 T1 单元零交集。详见 `deploy/monitoring/README.md`。

## WP-1 Xinference rerank 推理（新增单元，2026-11-21）

`finrag-xinference`（`xprobe/xinference:v4.2.0-cpu`，CPU 推理）承载
bge-reranker-v2-m3 精排，应用侧经 `.env` 的 `FINRAG_RERANK_BASE_URL=
http://127.0.0.1:9997/v1` 调用其 Jina 兼容端点 `POST /v1/rerank`。已并入
`install-quadlets.sh` 的幂等安装/启动链；无 secret（详见单元文件头注释）。

实测要点（2026-11-21，均在 WSL Ubuntu-22.04 / podman 4.6.2）：

- **镜像**：`v4.2.0-cpu`（版本化 CPU tag，无 latest）。镜像 9.24GB，经
  `docker.1ms.run` 直拉约 10 分钟；registries.conf 默认首 mirror
  `docker.m.daocloud.io` 对该大镜像实测仅 ~70KB/s 近乎停滞，换 1ms.run
  直拉后 ~16MB/s。镜像无默认服务命令（`Cmd=/bin/bash`），单元用
  `Exec=xinference-local -H 0.0.0.0 -p 9997` 启动。
- **鉴权**：xinference v4 默认强制首启 admin setup + 全端点 Bearer 鉴权
  （`GET /v1/models` 实测 401）。应用接线目标是免鉴权 Jina 端点（rerank
  复用 `FINRAG_API_KEY`），故按其官方测试开关设 `XINFERENCE_AUTH_ADVANCED=
  false`；端口仅回环，与 T1 栈同暴露面。
- **模型下载**：`HF_ENDPOINT=https://hf-mirror.com`（实测可达且首启下载
  成功，bge-reranker-v2-m3 2.2GB）；备选 `XINFERENCE_MODEL_SRC=modelscope`
  （亦实测可达，未启用）。
- **重启自恢复**：v4 **不会**从普通 launch 历史自动恢复模型（实测重启后
  模型列表空置 10 分钟）。需注册 autostart：`POST /v1/autostart/models`
  （body 见单元文件头注释；持久化于 `XINFERENCE_HOME` 命名卷）。已注册并
  **两轮重启实测**：模型约 4.3 / 4.7 分钟自动恢复、`/v1/rerank` 恢复 200。
  无需 ExecStartPost。
- **恢复窗口风险**：重启后约 4–5 分钟内容器已 healthy 但模型未就绪，
  此窗口内问答会在 rerank 阶段失败（ProviderError）；WSL 冷启动同理。
  拒答阈值标定（A3）不受影响，但演示前应确认模型已就绪。
- **时延参考**（2026-11-21 实测，30 候选/查询）：
  - 短文本（~40 字符 ×30）：首次推理冷启 20s，稳态 ~4s；
  - **真实切片（~575 字符均值 ×30）：192/110s（6 线程）与 187/129/111s
    （12 线程）——远超问答 P95 门，且与既有 `FINRAG_TIMEOUT=120` 掐边**；
    A3/A1 需按设计 §5 裁定（降 candidate_k / 拆独立 rerank 超时 /
    接受演示口径）。
  - CPU 争用：rerank 推理期间 WSL 12 vCPU 打满，同宿 Qdrant/Meili 响应变
    差（实测并发时 Qdrant 检索超 10s 客户端超时）；OMP 12 线程无收益，
    已回落默认 6 线程。
  - 首次推理冷启（每轮容器重启后第一发）另加 50–68s warmup。
