# FinRAG Saturn API server (Ollama-backed LLM) local runner.
# Start detached (default dev, keeps X-FinRAG-User fallback for e2e):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-api.ps1
# Production channel (fail-closed identity + bge-m3 vectors):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-api.ps1 -Env prod
# The effective env is recorded in data\api-env.txt so an idempotent re-run can
# warn when the requested env differs from what is actually listening.
# Logs: data\api.out.log, data\api.err.log
param([string]$Env = $(if ($env:FINRAG_ENV) { $env:FINRAG_ENV } else { "dev" }))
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
# embedding off); prod is fail-closed (Bearer/Cookie only, /docs off, anonymous
# public-level single-turn QA) and carries the T0-1 production vector channel:
# Ollama bge-m3, all corpora at 1024 dims. Rerank stays off (F-05 phase 1);
# T0-2 thresholds live in .env, never here.
$env:FINRAG_ENV = $Env
if ($Env -eq "prod") {
    $env:FINRAG_EMBEDDING_ENABLE = "true"
    $env:FINRAG_EMBEDDING_MODEL = "bge-m3"
    $env:FINRAG_EMBEDDING_DIM = "1024"
    $env:FINRAG_EMBEDDING_BATCH_SIZE = "32"
} else {
    $env:FINRAG_EMBEDDING_ENABLE = "false"
}
$env:FINRAG_RERANK_ENABLE = "false"
$env:FINRAG_BASE_URL = "http://127.0.0.1:11434/v1"
$env:FINRAG_API_KEY = "ollama"
$env:FINRAG_CHAT_MODEL = "qwen2.5-8k"
$env:FINRAG_TIMEOUT = "120"
$env:FINRAG_MAX_RETRIES = "1"
# Keep loopback LLM calls away from any system proxy.
$env:NO_PROXY = "127.0.0.1,localhost"
$env:no_proxy = "127.0.0.1,localhost"

Start-Process -FilePath $python `
    -ArgumentList @("-m", "uvicorn", "finrag_saturn.api.app:create_app", "--factory",
                    "--host", "127.0.0.1", "--port", "8010") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "api.out.log") `
    -RedirectStandardError (Join-Path $logDir "api.err.log")
Set-Content -Path $marker -Value $Env -NoNewline -Encoding ascii
Write-Host "API starting on http://127.0.0.1:8010 (env: $Env)"
