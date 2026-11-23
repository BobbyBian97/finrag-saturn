# FinRAG-Saturn T1-4 — 中间件加密备份与恢复

WSL Quadlet 四中间件（PostgreSQL/Qdrant/Meilisearch/Valkey）与运行时
`config/.env` 应用主密钥的备份 → age 加密 → 出机审批 → 恢复演练全链路。
产物与密钥一律落在 D 盘的同级 `finrag-saturn-local`（`backups/t1/`、
`secrets/backup/age/`、`tools/age/`，不入 git），全程不写 C 盘。

## 脚本组成

| 文件 | 侧 | 作用 |
| --- | --- | --- |
| `backup-middleware.sh` | WSL(root) | 四中间件一致性备份到 staging + manifest（sha256/大小）；另将 `finrag-saturn-local/config/.env` 备入 staging（WP-3 3a 联动，见"应用主密钥备份"） |
| `encrypt-backups.ps1` | Windows | staging 内每个产物 `age -r <pub>` 加密为 `.age`，删除明文（保留 manifest），逐文件记账 `local/backups/backup-log.csv` |
| `restore-drill.ps1` + `restore-drill-pg.sh` | Windows 编排 + WSL 执行 | 解密最新 `.age`（与 manifest 对账 sha256）→ PG canary 全流程演练 → 报告 `local/data/experiments/t1/restore-drill-<ts>.md` |

日常备份顺序：`backup-middleware.sh` → `encrypt-backups.ps1`（→ 需要时
`restore-drill.ps1` 验证可恢复性）。

## 备份产物布局

```
<finrag-saturn-local>/backups/t1/staging/   # staging（.age + manifest）
  env-<ts>.env.age                # 运行时 config/.env 全量（应用主密钥，见“应用主密钥备份”）
  pg-<ts>.dump.age                # pg_dump -Fc 自定义格式
  qdrant-<c>-<ts>.snapshot.age    # 逐集合快照（0 集合时为 qdrant-empty-<ts>.txt.age）
  meili-dump-<ts>.dump.age        # POST /dumps 导出（0 索引时为 meili-empty-<ts>.txt.age）
  valkey-<ts>.rdb.age             # BGSAVE 后的 dump.rdb
  manifest-<ts>.txt               # 明文保留：文件名/sha256/字节数（无敏感值）
<finrag-saturn-local>/backups/backup-log.csv  # 时间,文件,sha256,操作人（审计日志，明文）
<finrag-saturn-local>/secrets/backup/age/age.key|age.pub  # age 私钥/公钥（见“密钥托管”）
<finrag-saturn-local>/tools/age/age.exe|age-keygen.exe    # age v1.2.0（Windows amd64）
```

空态说明：T2 之前 Qdrant 0 集合、Meili 0 索引属预期，备份产出 `*-empty-<ts>.txt`
说明文件而非负载数据；PG 空库仍导出（恢复演练的基线）。

## age 工具与密钥

- 二进制：age v1.2.0（github.com/FiloSottile/age releases，Windows 侧经 Clash
  代理 `curl -x http://127.0.0.1:7890 -L -O` 下载，WSL 内无法直连 GitHub），
  安装到 `finrag-saturn-local/tools/age/`。
- 密钥对：`age-keygen -o <local>\secrets\backup\age\age.key`；公钥
  `age-keygen -y age.key > age.pub`。**公钥**（age1… 开头）可以公开；
  **私钥 `age.key` 绝不外传、不进备份包、不写报告**。
- 权限收紧（drvfs 默认过宽，`age-keygen` 会警告 world-readable）：

```powershell
icacls <local>\secrets\backup\age\age.key /inheritance:r /grant:r "${env:USERNAME}:F"
```

`encrypt-backups.ps1` 每次运行都会对 `age.key` 重放这条收紧命令（幂等），
避免新建/恢复密钥后 ACL 回退到继承状态；失败仅告警，不阻断加密。

## 应用主密钥备份（WP-3 3a/3b 联动）

- 运行时 `finrag-saturn-local/config/.env`（不入 git）持有应用主密钥：
  `FINRAG_TOTP_ENC_KEY`（TOTP 密钥库 AES-256-GCM 主密钥）、
  `FINRAG_QDRANT_API_KEY`、PG DSN 口令等。`backup-middleware.sh` 每次运行
  把它整份复制进 staging（`env-<ts>.env`），随后由 `encrypt-backups.ps1`
  与其余产物一起 age 加密、删除明文——与中间件备份同链路、同审批。
- **缺钥即 TOTP 全体失效**：`FINRAG_TOTP_ENC_KEY` 丢失时，恢复出来的
  备份中所有 `enc:v1:` TOTP 密文**永久不可解密**——恢复后全部用户的
  TOTP 绑定失效，只能解绑重绑（管理员置空后用户重新走绑定引导）。
  这是 3a 的 fail-closed 语义在恢复侧的体现：宁可失效重绑，不可静默
  接受不可验的密钥库。
- 恢复演练后如换机/换 `.env`：**必须**用备份里同一把 `FINRAG_TOTP_ENC_KEY`
  启动应用（`.env` 从 `env-<ts>.env.age` 解出落位），否则 TOTP 密文全部
  解不开；Qdrant 同理需 `FINRAG_QDRANT_API_KEY` 与容器侧
  `QDRANT_API_KEY`（`local/secrets/middleware/finrag-secrets.env`，
  经 podman secret `qdrant_api_key` 注入）一致。
- WP-3 3b 起 Qdrant 强制鉴权：`backup-middleware.sh` 的 Qdrant 调用与
  恢复上传都必须带 `api-key` 头（脚本内经 `curl -K -` 从 stdin 喂入，
  不上命令行）。

## 出机审批流程（.age 包离机）

1. 发起人执行备份链（backup → encrypt），确认 staging 内明文已删、
   `backup-log.csv` 已记账。
2. 审批人核对：staging 内每个 `.age` 的文件名与 `backup-log.csv` 记录一致、
   `manifest-<ts>.txt` 中 sha256 与 log 中 sha256 一致、`.age` 修改时间晚于
   明文 log 时间（即“先备份后加密”链路完整）。
3. 审批人批准后在审批记录（工单/邮件）登记：出机文件清单、manifest 时间戳、
   审批人与日期；`.age` + 对应 manifest 副本方可拷贝离机。
4. 离机介质建议二次加密（介质级 BitLocker/VeraCrypt），age 层之外再加一层。
5. 审计链路：`backup-log.csv` 与各 `manifest-<ts>.txt` 留存本机
   `finrag-saturn-local/backups/`，不随包出机。

## 密钥托管

- `age.key` 是**唯一**解密途径：age X25519 无后门、无托管，**私钥丢失即所有
  `.age` 备份永久不可恢复**。
- 托管建议（至少两份、异地/异质）：
  1. 密码管理器（KeePass/1Password 等）存私钥全文；
  2. 离线介质（U 盘/打印件）一份，与出机备份包分开存放；
  3. 不建议只留在这台机器的 `local/secrets/backup/age/`（机器故障即同灭）。
- 轮换：生成新 keypair → 新备份用新公钥加密 → 存量 `.age` 先解密重加密迁移
  → 迁移完成并抽验后再销毁旧私钥。
- 私钥泄露处置：视为全部备份泄露，立即轮换并按审批流程重新出机。

## 保留策略建议

- 每次正式备份全量加密（T1 数据量小，不做增量）。
- staging 内保留最近 ≥3 个时间戳的 `.age` + 全部 manifest；
  归档（月度/出机审批后）移至 `local/backups/t1/archive/`，至少保留 1 份月度
  归档离机。
- `backup-log.csv` 与 manifest 只增不删（审计链）。
- 空态阶段（T1）建议每周备份一次；T2 有业务数据后建议每日一次 +
  每次演练 `restore-drill.ps1`。

## 恢复步骤

统一入口 `restore-drill.ps1`（解密 → 对账 → canary 演练 → 报告 → 清理 scratch
库 `finrag_drill`）。真实灾难恢复按数据源分别执行（在 WSL 内）：

- **PG**：`age.exe -d -i age.key -o pg.dump <pg-ts>.dump.age` 后
  `podman exec -i finrag-pg pg_restore -U finrag -d <目标库> < pg.dump`
  （注意 `-i`：dump 在 WSL 侧，容器看不到，必须走 stdin；不带 `-i` 时
  `podman exec` 会静默丢弃 stdin）。
- **Qdrant**：`curl -X PUT --data-binary @<snapshot> -H "api-key: $QDRANT_API_KEY" http://127.0.0.1:6333/collections/<c>/snapshots/upload`
  恢复整集合（3b 起 Qdrant 强制鉴权，`QDRANT_API_KEY` 取自
  `local/secrets/middleware/finrag-secrets.env`；命令行引用变量而非明文落键）。
- **Meili**：`curl -X POST -H "Authorization: Bearer $MEILI_MASTER_KEY" -H 'Content-Type: application/json' -d '{"path":"/meili_data/<dumpdir>"}' http://127.0.0.1:7700/dumps`
  （dump 先解出 tar.gz 放回 `finrag-meili-data` 卷内再导入）。
- **Valkey**：停 `finrag-valkey.service` → 将解密出的 `dump.rdb` 经
  `podman cp` 放回卷 `/data/dump.rdb` → 重新 start。
- 恢复完成后跑 `deploy/t1-smoke.ps1` 全绿确认。

## 实测记录（2026-11-18）

- 备份 1 次：4 个产物（pg dump 881B / qdrant-empty / meili-empty / valkey rdb
  89B）+ manifest，全部 `.age` 加密、明文删除、log 记账。
- 抽验：valkey `.age` 解密回原 sha256 与 manifest 一致后即删临时件。
- PG 恢复演练：canary 5 行 dump→drop→restore 逐字校验 PASS；最新生产备份
  恢复 rc=0（空库 0 表，T2 前预期）；scratch 库清理确认。
- 踩坑（已固化注释在脚本内）：Valkey 8 `dir` 为 protected config 不可运行时
  CONFIG SET（部署已固定 /data，脚本改为校验+BGSAVE）；`podman exec` 不带
  `-i` 时 heredoc/stdin 不进容器；wsl.exe 会把整行命令交给 WSL 默认 shell
  重新解析（`--format` 字符串里不能含裸 `|`）。
