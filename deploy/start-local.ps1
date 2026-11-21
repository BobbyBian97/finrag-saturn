# FinRAG Saturn local runner: Streamlit + reverse SSH tunnel to the Tencent server.
# Start detached (survives the launching shell); returns immediately:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-local.ps1
# Production channel by default (this script is what autostart runs); the API
# env is forwarded to start-api.ps1 so logon/reboot recovery keeps prod
# fail-closed semantics. Dev override: -Env dev (or set FINRAG_ENV).
# Logs: data\streamlit.out.log, data\streamlit.err.log, data\tunnel.log,
# plus data\caddy.out.log / data\caddy.err.log for the T1 Caddy edge.
# T0-6: the tunnel moved to the background daemon deploy\start-tunnel.ps1
# (exponential-backoff reconnect + log rotation + idempotent start).
# T1: also starts the Caddy edge (deploy\start-caddy.ps1) and a hidden WSL
# keepalive so the Podman/MinIO distro survives logon sessions.
param([string]$Env = $(if ($env:FINRAG_ENV) { $env:FINRAG_ENV } else { "prod" }))
$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$python = Join-Path $root ".venv\Scripts\python.exe"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Starlette/Streamlit spool large uploads into process TEMP; keep it on D:
# (FINRAG_UPLOAD_TEMP_DIR or <repo>\data\tmp), never the system C: drive.
$uploadTemp = $env:FINRAG_UPLOAD_TEMP_DIR
if (-not $uploadTemp) { $uploadTemp = Join-Path $root "data\tmp" }
New-Item -ItemType Directory -Force -Path $uploadTemp | Out-Null
$env:TEMP = $uploadTemp
$env:TMP = $uploadTemp
$env:TMPDIR = $uploadTemp

# Point config at repo-root .env when present (FINRAG_ENV_FILE); explicit FINRAG_* wins.
$envFile = Join-Path $root ".env"
if (-not $env:FINRAG_ENV_FILE -and (Test-Path $envFile)) {
    $env:FINRAG_ENV_FILE = $envFile
}

# LAN access token: generated once, stored in data/access_token.txt (git-ignored).
$tokenFile = Join-Path $logDir "access_token.txt"
if (-not (Test-Path $tokenFile)) {
    $bytes = New-Object byte[] 18
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = [Convert]::ToBase64String($bytes).Replace("+", "A").Replace("/", "B").Replace("=", "")
    Set-Content -Path $tokenFile -Value $token -NoNewline -Encoding ascii
}
$env:FINRAG_ACCESS_TOKEN = (Get-Content -Path $tokenFile -Raw).Trim()

# WSL keepalive FIRST (WP-4 fix F5, 2026-11-21, drill record section 5.4-F5):
# WSL2 shuts the whole distro down once the last wsl.exe client exits, which
# kills Podman/MinIO inside Ubuntu-22.04. A hidden `sleep infinity` client
# holds the distro open. Idempotent: skip when a holder process already
# exists (same trick as data\run-minio.bat). Moved to the head of the chain
# (before start-ollama) so the distro/systemd/Quadlet container startup
# runs in PARALLEL with the Windows-side services - in the 2026-11-21
# drill the keepalive ran last and the finrag-* containers only reached
# Running ~90s after logon, on the A-clock critical path.
$wslHolder = Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" |
    Where-Object { $_.CommandLine -like "*sleep infinity*" }
if (-not $wslHolder) {
    Start-Process -FilePath "wsl.exe" `
        -ArgumentList @("-d", "Ubuntu-22.04", "-u", "root", "--", "sleep", "infinity") `
        -WindowStyle Hidden
    Write-Host "WSL keepalive started (Ubuntu-22.04)"
} else {
    Write-Host "WSL keepalive already running; nothing to do"
}

# Backing services: local Ollama LLM + FinRAG API (idempotent, detached).
& (Join-Path $root "deploy\start-ollama.ps1")
& (Join-Path $root "deploy\start-api.ps1") -Env $Env

# T2c: arq ingest worker — started ONLY when the queue backend is arq
# (explicit FINRAG_QUEUE_BACKEND env wins; else the repo .env line is checked).
# local mode keeps the in-process IngestRunner and starts nothing extra.
$queueBackend = $env:FINRAG_QUEUE_BACKEND
if (-not $queueBackend -and (Test-Path $envFile)) {
    $line = Select-String -Path $envFile -Pattern '^\s*FINRAG_QUEUE_BACKEND\s*=\s*arq\s*(#|$)' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($line) { $queueBackend = "arq" }
}
if ($queueBackend -eq "arq") {
    $startWorker = Join-Path $root "deploy\start-worker.ps1"
    if (Test-Path $startWorker) {
        & $startWorker
    } else {
        Write-Host "deploy\start-worker.ps1 missing; arq worker not started"
    }
} else {
    Write-Host "Queue backend is local; in-process ingest runner (no worker started)"
}

$env:FINRAG_API_BASE_URL = "http://127.0.0.1:8010"
$env:FINRAG_TIMEOUT = "130"

$listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue
if (-not $listener) {
    Start-Process -FilePath $python `
        -ArgumentList @("-m", "streamlit", "run", "src/finrag_saturn/ui/qa_app.py",
                        "--server.address", "0.0.0.0", "--server.port", "8501",
                        "--server.headless", "true", "--browser.gatherUsageStats", "false") `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "streamlit.out.log") `
        -RedirectStandardError (Join-Path $logDir "streamlit.err.log")
    Start-Sleep -Seconds 3
}

# Admin console (8502): start only when not already listening (idempotent).
$adminListener = Get-NetTCPConnection -LocalPort 8502 -State Listen -ErrorAction SilentlyContinue
if (-not $adminListener) {
    Start-Process -FilePath $python `
        -ArgumentList @("-m", "streamlit", "run", "src/finrag_saturn/ui/admin_app.py",
                        "--server.address", "0.0.0.0", "--server.port", "8502",
                        "--server.headless", "true", "--browser.gatherUsageStats", "false") `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "admin.out.log") `
        -RedirectStandardError (Join-Path $logDir "admin.err.log")
    Start-Sleep -Seconds 2
}

# Caddy edge (T1): same-origin public edge on 8088 (QA 8501 + /api/* to the
# FastAPI on 8010, browser-facing security headers) and LAN admin edge on
# 8089 -> admin 8502. start-caddy.ps1 is idempotent (8088 listening = up);
# guarded with Test-Path so an older checkout without the edge still boots.
$startCaddy = Join-Path $root "deploy\start-caddy.ps1"
if (Test-Path $startCaddy) {
    & $startCaddy
} else {
    Write-Host "deploy\start-caddy.ps1 missing; Caddy edge not started"
}

# Tunnel daemon: hidden background script (survives this shell, reconnects with
# exponential backoff, rotates data\tunnel.log). start-tunnel.ps1 exits on its
# own when a tunnel is already running, so repeated starts are safe.
Start-Process -FilePath "powershell.exe" `
    -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", (Join-Path $root "deploy\start-tunnel.ps1")) `
    -WorkingDirectory $root -WindowStyle Hidden
Write-Host "Tunnel daemon started (deploy\start-tunnel.ps1); log: data\tunnel.log"

# WP-2 b'' (2026-11-21) - warm-up hook, non-blocking. WP-4 fix F2
# (2026-11-21): embedding CPU pinning and the LLM warm-up are unified in
# start-warmup.ps1, which runs bge-m3 num_gpu=0 pinning right after the
# API is ready, then the qwen generate warm-up behind a free-VRAM gate
# (nvidia-smi, default >=4096 MiB; skips silently when another service
# e.g. ComfyUI holds the card), then the final bge-m3 re-pin. Both models
# stay resident (OLLAMA_MAX_LOADED_MODELS=2 from start-ollama.ps1, which
# no longer warms anything itself). Evidence and ruling:
# WP-2 b'' final ruling doc, 2026-11-21 (supersedes the earlier measured
# rollback - the old thrash only happened when bge-m3 first claimed GPU).
# Detached by contract: never waited on, exit code never checked; a
# warm-up failure must never break the boot chain.
Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile","-ExecutionPolicy","Bypass","-File",(Join-Path $root "deploy\start-warmup.ps1")) -WorkingDirectory $root -WindowStyle Hidden
Write-Host "Warm-up started detached (deploy\start-warmup.ps1: embedding CPU pin + LLM warmup); log: data\ollama-llm-warmup.out.log"
