# Caddy 边缘代理（T1）

宿主 Windows 上用 Caddy 做同源边缘：公网问答流量与管理端流量分离入口，浏览器可见统一安全响应头。TLS 仍在腾讯服务器 nginx 终结，本进程只跑明文 HTTP。

## 架构

```
公网问答：
浏览器 --https--> finrag.ai-bong.cn (服务器 nginx, TLS 终结)
                 --proxy_pass--> 服务器 127.0.0.1:8501
                 --反向 SSH 隧道 (-R 127.0.0.1:8501:127.0.0.1:8088)-->
                 Windows Caddy :8088 --/api/*--> FastAPI 127.0.0.1:8010
                                --其余----> Streamlit 问答 127.0.0.1:8501

局域网管理端：
浏览器 --http://<局域网IP>:8089--> Caddy :8089 --/api/*--> 127.0.0.1:8010
                                              --其余---> Streamlit 管理 127.0.0.1:8502
```

服务器 nginx **不变**：仍反代服务器本地 127.0.0.1:8501。改变的只是隧道本地端：
`deploy\start-tunnel.ps1` 的转发目标从 8501 改投 8088，使公网流量全部经过 Caddy。
Streamlit 的 websocket 升级由 Caddy `reverse_proxy` 默认透传，无需额外配置。

## 端口矩阵

| 端口 | 角色 | 绑定 | 暴露面 |
| --- | --- | --- | --- |
| 8088 | 公网边缘（经隧道） | 0.0.0.0 | 仅隧道回程流量可达（无防火墙放行时不对外） |
| 8089 | 局域网管理端边缘 | 0.0.0.0 | 默认被 Windows 防火墙拦截（未放行），当前仅本机可达；如需局域网直连管理端，需显式放行 8089/tcp |
| 8501 | Streamlit 问答上游 | 0.0.0.0 | 本机/局域网直连仍在（回滚通道） |
| 8502 | Streamlit 管理上游 | 0.0.0.0 | 同上 |
| 8010 | FastAPI 上游 | 127.0.0.1 | 仅本机 |
| 服务器 8501 | nginx 上游（服务器侧） | 127.0.0.1 | 仅服务器本机 |

## 启停

- 启动（幂等，8088 与 8089 **都**已监听才跳过；只监听其一视为半死状态，脚本
  报错并提示先停旧进程，不会起第二个注定绑定失败实例）：
  `powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-caddy.ps1`
  已并入 `deploy\start-local.ps1`（8501/8502 之后、隧道守护之前），登录自启自动带上。
- 运行时状态目录：Caddy 在 Windows 默认把 autosave/PKI 状态写到
  `%AppData%\Caddy`（即 C 盘）。启动脚本为子进程把 `AppData` 重定向到
  `data\caddy-data`，状态全部落 D 盘；`%AppData%` 仅在子进程内生效，不影响系统。
- 日志：`data\caddy.out.log`、`data\caddy.err.log`。
  Caddy 的结构化运行日志默认走 stderr，因此排障看 `caddy.err.log`（out.log 通常为空）。
- 停止：`Get-NetTCPConnection -LocalPort 8088 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }`
- 二进制：`data\bin\caddy.exe`（data/ 已 git-ignored，不入库；当前版本 **v2.11.9**，下载见下节）。

## 回滚

- 隧道回滚（公网直连 Streamlit、绕过 Caddy）：先停现守护与 ssh（进程命令行含
  `-R 127.0.0.1:8501:127.0.0.1:` 者），再
  `powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-tunnel.ps1 -TargetPort 8501`。
  默认参数（8088）即恢复经 Caddy 路径。
- Caddy 完全退出：停止上述进程即可；隧道 `-TargetPort 8501` 后公网不再依赖 Caddy。
  若只改了 Caddyfile，重启 Caddy 进程即生效（无 admin API，不支持 reload）。

## Caddy 升级

1. 经代理下载新稳定版（国内直连 GitHub release CDN 通常不通）：
   `curl.exe -x http://127.0.0.1:7890 -L -o caddy.zip https://github.com/caddyserver/caddy/releases/download/v<版本>/caddy_<版本>_windows_amd64.zip`
2. 解压后仅保留 `caddy.exe` 覆盖 `data\bin\caddy.exe`（临时文件放 `data\tmp`，勿落 C 盘）。
3. `data\bin\caddy.exe validate --config deploy\caddy\Caddyfile --adapter caddyfile` 通过后，停旧进程、跑 start-caddy.ps1。
4. 版本记录：v2.11.9（2026-11-18 部署，sha256 ad93112d...9e472）。

## 安全头与 CSP 取舍

`X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、
`Referrer-Policy: no-referrer`、`Permissions-Policy: camera=(), microphone=(), geolocation=()`、
显式删除 `Server`（上游 uvicorn 会透出）与 `Via`（兜底：无论上游或代理是否注入，
出口响应都不携带这两个指纹头）。**未设 CSP**：
以上响应头均不限制脚本加载，Streamlit 前端原样可用
（实测页面与 websocket 正常）。若未来 Streamlit 升级后页面异常，再对 :8088 非 /api
路径补 CSP，需放行 `'unsafe-inline' 'unsafe-eval'` 与 `connect-src ws: wss:`，
并在本节记录取舍。8089 与 8088 安全头一致；8089 额外路由 `/api/*` 便于管理端
浏览器侧将来直调（当前 UI 仍是 Streamlit 服务端 httpx 调 8010，该路由暂无流量）。

## healthcheck

`deploy\healthcheck.ps1` 含 6 项：API /healthz、8501/8502 监听、隧道 ssh
（匹配任意本地目标端口的 `-R 127.0.0.1:8501:127.0.0.1:<port>`）、Caddy 公网边
`GET http://127.0.0.1:8088/_stcore/health`（期望 200）、Caddy 管理边
`GET http://127.0.0.1:8089/`（期望 200）。
