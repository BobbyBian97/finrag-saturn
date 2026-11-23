# Security Policy / 安全策略

## Supported versions / 支持版本

| Version | Supported |
| --- | --- |
| 0.2.x | ✅ |
| < 0.2 | ❌ |

安全修复只进入受支持的最新版本；升级前请先阅读 release notes。

## Reporting a vulnerability / 报告漏洞

**请不要通过公开 issue 报告安全漏洞。**

- 首选：GitHub 仓库 **Security → Report a vulnerability**（Private vulnerability reporting）。
- 若该入口暂不可用：请通过维护者 GitHub 主页所列的私下联系方式联系，不要在公开渠道披露细节。
- 报告中请附：受影响版本 / 提交、复现步骤、影响范围、最小复现数据。
- 请使用测试数据；不要上传生产数据、真实凭据、`.env` 或数据库文件。

我们尽量在 5 个工作日内确认收到报告，并在评估后给出修复计划或缓解措施。修复发布前，请勿公开漏洞细节。

## Scope / 范围

重点关注：

- 登录、会话、口令策略、TOTP 与权限过滤绕过；
- 角色 × 部门 × 语料 × 数据分级（public / internal / sensitive）越权；
- 引用对齐、拒答逻辑与提示词注入导致的无据回答；
- 文档上传、解析器、路径处理与远程资源访问；
- 审计哈希链篡改、日志泄漏与凭据泄漏；
- 依赖供应链与 CI 配置安全。

以下通常不作为安全漏洞处理：缺少安全响应头但无实际利用路径、需要物理接触设备的攻击、社会工程、以及仅影响已明确标注为演示环境的默认口令。

## English summary

Please do not open public issues for security problems. Use GitHub **Security → Report a vulnerability** (private vulnerability reporting), or contact the maintainer privately. Include the affected version/commit, reproduction steps, impact, and a minimal test case. Do not include production data or real credentials. We aim to acknowledge reports within 5 business days.
