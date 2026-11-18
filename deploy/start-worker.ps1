# FinRAG Saturn arq ingest worker starter (T2c).
#
# Requires the repo .env to select FINRAG_QUEUE_BACKEND=arq (plus
# FINRAG_STORE_BACKEND=postgres and a reachable Valkey); the worker itself is
# fail-closed — it exits non-zero when Valkey/PG are unreachable, and the
# failure is visible in data\worker.err.log rather than a silent no-op.
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-worker.ps1
#
# The repo root and interpreter are resolved from THIS script's location
# (deploy\ → parent), so a live-repo copy and a worktree copy each start their
# own adjacent checkout. Idempotent: skip when a finrag_saturn.worker process
# from the same root is already running (queue_name in .env scopes ownership).
# Logs: data\worker.out.log / data\worker.err.log (D: drive only).
# Rollback: stop the python process running "-m finrag_saturn.worker".
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (-not (Test-Path $python)) {
    Write-Host "python not found at $python; run pip install -e `".[api,queue]`" first"
    exit 1
}

# Worker materializes uploads through the same temp-dir policy as the API
# (D: only, never the system C: TEMP).
$uploadTemp = $env:FINRAG_UPLOAD_TEMP_DIR
if (-not $uploadTemp) { $uploadTemp = Join-Path $root "data\tmp" }
New-Item -ItemType Directory -Force -Path $uploadTemp | Out-Null
$env:TEMP = $uploadTemp
$env:TMP = $uploadTemp
$env:TMPDIR = $uploadTemp

# Point app config at repo-root .env when present (FINRAG_ENV_FILE); explicit
# FINRAG_* env vars still win.
$envFile = Join-Path $root ".env"
if (-not $env:FINRAG_ENV_FILE -and (Test-Path $envFile)) {
    $env:FINRAG_ENV_FILE = $envFile
}

$existing = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*finrag_saturn.worker*" }
if ($existing) {
    Write-Host "finrag worker already running (PID $($existing.ProcessId)); nothing to do"
    exit 0
}

$proc = Start-Process -FilePath $python `
    -ArgumentList @("-m", "finrag_saturn.worker") `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logDir "worker.out.log") `
    -RedirectStandardError (Join-Path $logDir "worker.err.log")
Start-Sleep -Seconds 5
if ($proc.HasExited) {
    Write-Host "finrag worker exited immediately (code $($proc.ExitCode)); check data\worker.err.log - Valkey/PG reachable and FINRAG_QUEUE_BACKEND=arq with FINRAG_STORE_BACKEND=postgres set?"
    exit 1
}
Write-Host "finrag worker started (PID $($proc.Id)); logs: data\worker.out.log, data\worker.err.log"
