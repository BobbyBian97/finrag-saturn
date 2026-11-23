# Ollama local LLM runner for FinRAG Saturn (models stay on D:).
# Start detached:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-ollama.ps1
# Logs: data\ollama.out.log, data\ollama.err.log
$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$ollama = "C:\Users\Bobby\AppData\Local\Programs\Ollama\ollama.exe"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$listener = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host "Ollama already listening on 11434"
    return
}

$env:OLLAMA_MODELS = "D:\ollama\models"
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
