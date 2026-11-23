# FinRAG Saturn API server (Ollama-backed LLM) local runner.
# Start detached (default dev, keeps X-FinRAG-User fallback for e2e):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-api.ps1
# Production channel (fail-closed identity + bge-m3 vectors):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-api.ps1 -Env prod
# The effective env is recorded in data\api-env.txt so an idempotent re-run can
# warn when the requested env differs from what is actually listening.
# Monitoring scrape: the API always keeps its loopback listener on 127.0.0.1:8010
# and additionally binds the WSL virtual-adapter IP (auto-probed below) so the
# Prometheus container inside WSL can scrape /metrics through the NAT gateway.
# Pass -NoMonitorBind to skip the extra bind (loopback only).
# Logs: data\api.out.log, data\api.err.log
param(
    [string]$Env = $(if ($env:FINRAG_ENV) { $env:FINRAG_ENV } else { "dev" }),
    [switch]$NoMonitorBind
)
$ErrorActionPreference = "Continue"
if (-not $Env) { $Env = "dev" }
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$python = Join-Path $root ".venv\Scripts\python.exe"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Starlette spools multipart parts >1MiB into the process TEMP dir. Point TEMP/TMP/TMPDIR
# at D: (FINRAG_UPLOAD_TEMP_DIR or <repo>\data\tmp) so uploads never touch C:.
$uploadTemp = $env:FINRAG_UPLOAD_TEMP_DIR
if (-not $uploadTemp) { $uploadTemp = Join-Path $root "data\tmp" }
New-Item -ItemType Directory -Force -Path $uploadTemp | Out-Null
$env:TEMP = $uploadTemp
$env:TMP = $uploadTemp
$env:TMPDIR = $uploadTemp

# Point app config at repo-root .env when present (FINRAG_ENV_FILE); equal to running
# from the repo root, but explicit FINRAG_* env vars still win. Skip when missing.
# TEMP/TMP/TMPDIR above never depend on this file.
$envFile = Join-Path $root ".env"
if (-not $env:FINRAG_ENV_FILE -and (Test-Path $envFile)) {
    $env:FINRAG_ENV_FILE = $envFile
}

$marker = Join-Path $logDir "api-env.txt"
$listener = Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $runningEnv = if (Test-Path $marker) { (Get-Content -Path $marker -Raw).Trim() } else { "unknown" }
    if ($runningEnv -ne "unknown" -and $runningEnv -ne $Env) {
        Write-Host "API already listening on 8010 but running env is '$runningEnv' (requested '$Env'); NOT restarted. Stop the API process before switching env."
    } else {
        Write-Host "API already listening on 8010 (env: $runningEnv)"
    }
    return
}

# Explicit env selection. dev keeps the legacy e2e channel (X-FinRAG-User fallback,
# embedding off, rerank off); prod is fail-closed (Bearer/Cookie only, /docs off,
# anonymous public-level single-turn QA) and carries the T0-1 production vector
# channel: Ollama bge-m3, all corpora at 1024 dims.
# Prod rerank is GOVERNED BY .env (WP-1 final ruling 2026-11-21: enabled via
# FINRAG_RERANK_ENABLE=true; refusal threshold 0.80 is calibrated on RERANK
# scores, not cosine). One-key rollback = edit .env; this script no longer
# hard-codes the switch. Hard dependency: Xinference 127.0.0.1:9997
# (bge-reranker-v2-m3) must be up - during its recovery window prod QA fails
# LOUD at the rerank stage (ProviderError, no silent degradation; measured
# WSL cold-boot autostart ~16.5 min). Supersedes F-05 phase 1 "rerank off".
# T0-2 thresholds live in .env, never here. Rerank-off rollback must also
# switch FINRAG_REFUSAL_MIN_SCORE to the cosine scale (0.595) - see .env.
$env:FINRAG_ENV = $Env
if ($Env -eq "prod") {
    $env:FINRAG_EMBEDDING_ENABLE = "true"
    $env:FINRAG_EMBEDDING_MODEL = "bge-m3"
    $env:FINRAG_EMBEDDING_DIM = "1024"
    $env:FINRAG_EMBEDDING_BATCH_SIZE = "32"
} else {
    # dev: legacy e2e channel - deterministic without vector/rerank deps.
    $env:FINRAG_EMBEDDING_ENABLE = "false"
    $env:FINRAG_RERANK_ENABLE = "false"
}
$env:FINRAG_BASE_URL = "http://127.0.0.1:11434/v1"
$env:FINRAG_API_KEY = "ollama"
$env:FINRAG_CHAT_MODEL = "qwen2.5-8k"
$env:FINRAG_TIMEOUT = "120"
$env:FINRAG_MAX_RETRIES = "1"
# Keep loopback LLM calls away from any system proxy.
$env:NO_PROXY = "127.0.0.1,localhost"
$env:no_proxy = "127.0.0.1,localhost"

# Monitoring scrape link (T3): probe the WSL virtual adapter's host-side IPv4
# address. WSL reaches the Windows host through this NAT gateway IP, so binding
# it lets the Prometheus container inside WSL scrape /metrics while the API
# keeps its loopback listener untouched (deploy\serve_api.py binds 127.0.0.1
# first and only *tries* the extra host - a failed bind is a warning, never a
# startup failure). No firewall changes; nothing listens on 0.0.0.0.
if (-not $NoMonitorBind) {
    $wslIp = $null
    try {
        $wslIp = (Get-NetIPAddress -InterfaceAlias 'vEthernet (WSL)' `
            -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object { $_.IPAddress } |
            Select-Object -First 1).IPAddress
    } catch {
        # Older/custom WSL networking may not expose this adapter: warn and
        # fall back to loopback-only (Prometheus target stays DOWN until the
        # operator passes FINRAG_API_EXTRA_HOSTS manually).
        Write-Host "WARN: WSL adapter 'vEthernet (WSL)' not found; API stays loopback-only. Prometheus target will be DOWN."
    }
    if ($wslIp) {
        $env:FINRAG_API_EXTRA_HOSTS = "$wslIp"
        Write-Host "Monitoring bind: extra host $wslIp (WSL NAT gateway; disable with -NoMonitorBind)"
    } else {
        Write-Host "WARN: no WSL gateway IP detected; continuing loopback-only."
    }
} else {
    # Honor the switch even when the operator's environment already carries
    # FINRAG_API_EXTRA_HOSTS: clear it so serve_api.py binds loopback only.
    $env:FINRAG_API_EXTRA_HOSTS = $null
    Write-Host "Monitoring extra bind skipped (-NoMonitorBind); API loopback-only."
}

# deploy\serve_api.py keeps the exact uvicorn semantics (127.0.0.1:8010 primary,
# factory app) and additionally binds FINRAG_API_EXTRA_HOSTS when set above.
$serveScript = Join-Path $root "deploy\serve_api.py"
Start-Process -FilePath $python `
    -ArgumentList @($serveScript, "--host", "127.0.0.1", "--port", "8010") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "api.out.log") `
    -RedirectStandardError (Join-Path $logDir "api.err.log")
Set-Content -Path $marker -Value $Env -NoNewline -Encoding ascii
if ($env:FINRAG_API_EXTRA_HOSTS) {
    Write-Host "API starting on http://127.0.0.1:8010 + http://$($env:FINRAG_API_EXTRA_HOSTS):8010 (env: $Env)"
} else {
    Write-Host "API starting on http://127.0.0.1:8010 (env: $Env)"
}
