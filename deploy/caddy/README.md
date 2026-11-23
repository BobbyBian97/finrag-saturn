# Caddy 边缘代理（容器化）

`finrag-caddy` 是 WSL Podman 内的常驻容器（镜像 `docker.io/library/caddy:2.10-alpine`），
做同源边缘：公网问答流量与局域网管理流量分离入口，浏览器可见统一安全响应头。
TLS 仍在腾讯服务器 nginx 终结，本容器只跑明文 HTTP（`auto_https off`、
`admin off`）。

## 架构

```
公网问答：
浏览器 --https--> finrag.ai-bong.cn（服务器 nginx，TLS 终结）
                 --proxy_pass--> 服务器 127.0.0.1:8501
                 --ssh -R（finrag-tunnel 容器）--> finrag-caddy:8088
                      --/api/*--> finrag-api:8010
                      --其余----> finrag-qa:8501

局域网管理端：
浏览器 --http://<局域网IP>:8089--> Windows portproxy --> WSL:8089
                      --/api/*--> finrag-api:8010
                      --其余----> finrag-admin:8502
```

上游全部使用 `finrag-net` 容器 DNS（`finrag-api`/`finrag-qa`/`finrag-admin`），
不再依赖任何 Windows 侧进程或回环端口。Streamlit 的 websocket 升级由 Caddy
`reverse_proxy` 默认透传，无需额外配置。

## 端口矩阵

| 端口 | 角色 | 绑定（WSL 内） | 暴露面 |
| --- | --- | --- | --- |
| 8088 | 公网边缘（供隧道 `-R`） | `127.0.0.1:8088` | 仅隧道容器回程可达 |
| 8089 | 局域网管理端边缘 | `0.0.0.0:8089` | Windows portproxy + 防火墙限定家庭 LAN |
| 8501 | Streamlit 问答上游（容器内部） | 容器网络 | 仅 `finrag-net` |
| 8502 | Streamlit 管理上游（容器内部） | 容器网络 | 仅 `finrag-net` |
| 8010 | FastAPI 上游 | `127.0.0.1:8010`（另供运维） | 本机与容器网络 |

Windows 侧 `deploy/network/setup-network.ps1` 负责
`0.0.0.0:8089 → <WSL-IP>:8089` 的 portproxy 与 LAN 子网防火墙规则，
由最高权限登录任务在 WSL 启动后执行。

## 配置与启停

- Caddyfile 源：`deploy/caddy/Caddyfile`，由 `deploy/podman/install-app.sh`
  安装到 `/etc/finrag/caddy/Caddyfile`（只读挂载进容器）。
- 单元：`deploy/podman/finrag-caddy.container`（`After=finrag-api/qa/admin`）。
- 启停：

```bash
# WSL root：
systemctl restart finrag-caddy.service      # 改 Caddyfile 后重启生效
podman logs -f finrag-caddy
```

不保留 Windows 版 `caddy.exe` 与 `start-caddy.ps1`；旧文件仅在
`finrag-saturn-local/tools/legacy/` 留档，不再参与运行。

## 安全头与 CSP 取舍

`X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、
`Referrer-Policy: no-referrer`、`Permissions-Policy: camera=(), microphone=(), geolocation=()`、
显式删除 `Server`（上游 uvicorn 会透出）与 `Via`（兜底：无论上游或代理是否注入，
出口响应都不携带这两个指纹头）。**未设 CSP**：
以上响应头均不限制脚本加载，Streamlit 前端原样可用（实测页面与 websocket 正常）。
若未来 Streamlit 升级后页面异常，再对 :8088 非 `/api` 路径补 CSP，需放行
`'unsafe-inline' 'unsafe-eval'` 与 `connect-src ws: wss:`，并在本节记录取舍。
8089 与 8088 安全头一致；8089 额外路由 `/api/*` 便于管理端浏览器侧将来直调
（当前 UI 仍是 Streamlit 服务端 httpx 调 `finrag-api:8010`）。

## healthcheck

`deploy/healthcheck.sh`（WSL）检查 8088 `/_stcore/health` 与 8089 `/`；
`deploy/healthcheck.ps1`（Windows）检查 portproxy、Ollama 与两个边缘入口，
容器列表由 `podman ps`/systemd 单元状态汇总。
