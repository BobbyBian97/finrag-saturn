# FinRAG-Saturn

企业级金融检索增强生成（RAG）系统：金融级可信问答——引用溯源 · 拒答机制 · 私有化合规 · 评测体系。

设计依据：`docs/开发架构设计及功能设计书-企业级金融RAG.md`（FRS-RA-003）。
当前阶段：一期功能已点亮（F-01~F-11，里程碑 M1~M3）；评测（F-12）仍为二期占位（501）。

## 一期能力

| 功能 | 说明 |
| --- | --- |
| F-01/F-02 文档接入 | pdf/docx/html/xlsx/csv/txt/md（OFD 明确报错）；块级切片 + 句读边界 + 表格整体保留 |
| F-03 索引 | SQLite 持久化 + BM25（中文双字切分）+ numpy 余弦向量，支持增量/删除/全量重建 |
| F-04/F-05 检索 | BM25 + 向量双路召回，RRF 融合；可选外部重排（未启用时按融合序截断） |
| F-06/F-08 生成 | 定界资料提示词、[n] 引用对齐、三条件拒答；拒答不入引用 |
| F-07 会话 | 会话列表/追问/历史，历史注入生成上下文（条数可配） |
| F-09 语料管理 | 文档列表/状态/删除、解析质量报告、索引统计与重建 |
| F-10/F-11 安全 | 登录认证与会话、口令策略、三员分立、角色×部门×语料×分级前置过滤；全链路审计（登录/账号/业务事件） |

管理端全部业务端点（文档、索引、审计、评测、用户管理）只接受登录会话
（`Authorization: Bearer`），不再信任可伪造的 `X-FinRAG-User`；问答端一期仍以
`X-FinRAG-User` 标识（本地 users 表，dev 环境空库自动预置 admin，TQ-6 确认后升级 SSO）。
管理动作按三员角色隔离执行。

## 安装

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[api,ui,dev]"   # Windows Git Bash
```

## 启动

```bash
# API 服务（健康检查 http://127.0.0.1:8000/healthz）
.venv/Scripts/python.exe -m uvicorn finrag_saturn.api.app:create_app --factory

# 问答端 / 管理端（Streamlit）
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/qa_app.py
.venv/Scripts/python.exe -m streamlit run src/finrag_saturn/ui/admin_app.py
```

## 管理端登录与账号运维

管理端启用登录门禁：未登录时不发起任何 API 请求；三员账号通过
`POST /api/v1/auth/login` 获取 Bearer 会话，页面导航与 API 权限双重限制。

### 首次启动与默认账号

1. 首次启动前设置 `FINRAG_ADMIN_PASSWORD`（须满足口令复杂度策略），仅用于为种子账号
   `admin` 写入初始密码；该账号首次登录会被强制改密。
2. 生产上线前应禁用或重命名默认 `admin`，改用 CLI 创建实名三员账号。
3. 创建账号（临时密码只打印一次，账号首次登录强制改密）：

```bash
.venv/Scripts/python.exe -m finrag_saturn.cli create-user zhangsan --role sysadmin --dept 信息科技部
.venv/Scripts/python.exe -m finrag_saturn.cli create-user lisi --role secadmin --dept 安全部
.venv/Scripts/python.exe -m finrag_saturn.cli create-user wangwu --role auditor --dept 审计部
.venv/Scripts/python.exe -m finrag_saturn.cli list-users
.venv/Scripts/python.exe -m finrag_saturn.cli audit-verify   # 校验审计哈希链
```

### 角色与权限

| 角色 | 中文 | 可见页面 | 主要权限 |
| --- | --- | --- | --- |
| `sysadmin` | 系统管理员 | 文档接入 / 语料管理 / 索引状态 / 评测看板 | 语料上传删除、索引重建、质量报告 |
| `secadmin` | 安全管理员 | 用户与安全 | 创建/改角色/禁用/启用/重置口令/解锁（不含系统管理员账号） |
| `auditor` | 安全审计员 | 审计检索 | 仅审计查看，不能管理系统或用户 |

安全管理员在「用户与安全」页创建账号或重置口令后，一次性临时密码只显示一次；
三权分立下不能操作自己的角色、禁用或重置自己，且系统保护最后一名安全管理员。
为防止安全管理员借创建账号或重置口令取得业务权限，`sysadmin` 账号只能由运维
通过本地 CLI 创建/设密，API 拒绝创建、提升或重置系统管理员。

### 会话与口令策略

- 会话绝对有效期 8 小时、空闲 30 分钟超时，每用户最多 3 个并发会话（登录裁剪最旧）。
- 连续 5 次登录失败锁定 30 分钟；成功登录清零；触发锁定时即时吊销该账号全部会话。
- 口令至少 12 位，包含大写/小写/数字/特殊字符中至少 3 类，不得包含用户名；
  90 天定期更换，最近 5 次口令不可复用。
- 首次登录、口令重置或过期后只签发改密专用短时令牌，改密成功吊销全部会话并要求重新登录。
- 审计事件按行写入 SHA-256 哈希链并维护链头锚点：并发写入使用 `BEGIN IMMEDIATE`
  串行化，`audit-verify` 可同时发现中途篡改与尾部截断；审计留存低于 180 天将拒绝启动。

### 退出

侧栏「退出登录」调用 `POST /api/v1/auth/logout` 吊销服务端会话（网络失败时仍清空本地
会话与健康缓存），随后回到登录页。会话过期、禁用、重置口令同样会立即失效。

部署到测评环境前，请按 `docs/等保三级部署与安全配置.md` 完成 TLS、数据目录 ACL、
审计保留 ≥180 天与默认账号处置。

## 测试与检查

```bash
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m ruff check .
```

## 分层规则（FRS-RA-003 3.2）

`ui/` `api/` → `services/` → `core/` → `types/config/exceptions`；`adapters/` 实现 `core/` 的 Protocol。
`core/` 禁止依赖 fastapi/streamlit/pydantic 及 `api/`、`ui/`、`adapters/`（tests/test_layering.py 断言）。

## 文档

| 编号 | 文档 |
| --- | --- |
| FRS-RA-001 | docs/需求调研书-企业级金融RAG.md |
| FRS-RA-002 | docs/业务需求图-企业级金融RAG.md（.drawio 为图形主源） |
| FRS-RA-003 | docs/开发架构设计及功能设计书-企业级金融RAG.md |
