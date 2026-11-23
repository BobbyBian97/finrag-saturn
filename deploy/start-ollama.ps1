# Ollama local LLM runner for FinRAG Saturn (Windows-native; the only
# non-container runtime component).
# Start detached:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-ollama.ps1
# Logs: <finrag-saturn-local>\logs\ollama.out.log / ollama.err.log
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "_paths.ps1")
$local = Get-FinragLocalRoot -RepoRoot $root
$logDir = Join-Path $local "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Locate ollama.exe without assuming a machine-specific install path:
# FINRAG_OLLAMA_EXE > PATH > per-user/per-machine default install dirs.
$ollama = $env:FINRAG_OLLAMA_EXE
if (-not $ollama) {
    $cmd = Get-Command ollama.exe -ErrorAction SilentlyContinue
    if ($cmd) { $ollama = $cmd.Source }
}
if (-not $ollama) {
    $candidates = @()
    if ($env:LOCALAPPDATA) { $candidates += Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe" }
    if ($env:ProgramFiles) { $candidates += Join-Path $env:ProgramFiles "Ollama\ollama.exe" }
    if (${env:ProgramFiles(x86)}) { $candidates += Join-Path ${env:ProgramFiles(x86)} "Ollama\ollama.exe" }
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { $ollama = $candidate; break }
    }
}
if (-not $ollama -or -not (Test-Path $ollama)) {
    Write-Host "ollama.exe not found; install Ollama or set FINRAG_OLLAMA_EXE"
    exit 1
}

# Probe the API, not a raw TCP listener: the Windows portproxy for the WSL
# gateway (<vEthernet>:11434 -> 127.0.0.1:11434) also listens on this port
# even when Ollama is down, so Get-NetTCPConnection would false-positive.
$ollamaUp = $false
try {
    $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" `
        -TimeoutSec 2 -ErrorAction Stop
    $ollamaUp = $true
} catch {}
if ($ollamaUp) {
    Write-Host "Ollama already listening on 11434"
    return
}

# Model dir precedence: OLLAMA_MODELS env > local config .env >
# <finrag-saturn-local>\data\ollama-models (junction to D:\ollama\models).
# Keep weights off the system drive by default; existing deployments can pin a
# shared location (e.g. OLLAMA_MODELS=D:/ollama/models) via env or config .env.
$modelsDir = $env:OLLAMA_MODELS
if (-not $modelsDir) {
    $envFile = Get-FinragEnvFile -RepoRoot $root -LocalRoot $local
    if ($envFile) {
        $line = Select-String -Path $envFile -Pattern '^\s*OLLAMA_MODELS\s*=\s*(.+?)\s*$' -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($line) {
            $modelsDir = $line.Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")
        }
    }
}
if (-not $modelsDir) { $modelsDir = Join-Path $local "data\ollama-models" }
New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
$env:OLLAMA_MODELS = $modelsDir
$env:OLLAMA_KEEP_ALIVE = "-1"
# WP-2 b'' (2026-11-21, measured by A1): allow BOTH models resident.
# The old T0-5 warning ("never set OLLAMA_MAX_LOADED_MODELS=2 on the 6GB
# card; dual residency squeezes qwen to pure CPU, ~105s/req") is TRUE ONLY
# when bge-m3 first claims the GPU. New measurements (2026-11-21 evening):
#   - MAX=2 alone: still evicts qwen (bge-m3 enters GPU at 1.55GiB, the
#     scheduler then deems qwen unaffordable and swaps it out).
#   - MAX=2 + bge-m3 first-load pinned to CPU (the pin embed carries
#     "options":{"num_gpu":0}): stable coexistence - qwen2.5-8k GPU-resident
#     (size_vram ~5.14GB), bge-m3 CPU-resident (size_vram=0, ~643MB RSS);
#     embed 0.076-0.101s, generate 0.32-1.04s, no swap on app traffic.
# PAIR RULE: OLLAMA_MAX_LOADED_MODELS=2 must ship together with the
# num_gpu=0 CPU pin for bge-m3. Setting 2 without the pin reproduces the
# old failure (qwen pushed to pure CPU, e93e590: ~105s/token).
$env:OLLAMA_MAX_LOADED_MODELS = "2"

Start-Process -FilePath $ollama -ArgumentList @("serve") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "ollama.out.log") `
    -RedirectStandardError (Join-Path $logDir "ollama.err.log")

# WP-4 fix F2 (2026-11-21, drill record section 5.4-F2): the inline embedding
# warm-up that used to live here is DELETED. On the 5400rpm D: HDD its
# 120s-timeout-and-abort loop killed the in-flight 5.7GB bge-m3 load twice
# during the real-reboot drill (both rounds timed out), and its cold read
# competed with the API imports on the same disk. embedding CPU pinning and
# LLM warm-up are now unified in start-warmup.ps1, which runs bge-m3 CPU
# pinning (single attempt, -TimeoutSec 300) right after the API is ready,
# then the qwen generate warm-up behind the free-VRAM gate, and finishes
# with the bge-m3 re-pin. No waiting here: start-ollama only starts the
# server and returns, keeping the boot chain's critical path short.
Write-Host "Ollama starting on http://127.0.0.1:11434 (embedding CPU pin + LLM warmup unified in start-warmup.ps1, run after API ready)"
