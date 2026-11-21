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
#   - MAX=2 + bge-m3 first-load pinned to CPU (warm-up body below carries
#     "options":{"num_gpu":0}): stable coexistence - qwen2.5-8k GPU-resident
#     (size_vram ~5.14GB), bge-m3 CPU-resident (size_vram=0, ~643MB RSS);
#     embed 0.076-0.101s, generate 0.32-1.04s, no swap on app traffic.
# PAIR RULE: OLLAMA_MAX_LOADED_MODELS=2 must ship together with the
# num_gpu=0 pin below. Setting 2 without the pin reproduces the old
# failure (qwen pushed to pure CPU, e93e590: ~105s/token).
$env:OLLAMA_MAX_LOADED_MODELS = "2"

Start-Process -FilePath $ollama -ArgumentList @("serve") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "ollama.out.log") `
    -RedirectStandardError (Join-Path $logDir "ollama.err.log")

# Wait for the server, then warm ONLY the embedding model in the background,
# PINNED TO CPU and resident forever: the warm-up body carries
# "options":{"num_gpu":0} + "keep_alive":-1. WP-2 b'' (2026-11-21): the CPU
# pin is what makes dual residency work on the 6GB card - bge-m3 never claims
# VRAM, so qwen2.5-8k can hold the GPU exclusively (it is warmed separately by
# deploy\start-warmup.ps1 behind a free-VRAM gate). App requests without
# options reuse the resident CPU-pinned instance and never trigger a swap.
# Supersedes the R4/T3 posture of "warm embedding only, LLM cold-loads on
# first QA": with the pin measured, embed 0.076-0.101s / chat 0.32s.
for ($i = 0; $i -lt 60; $i++) {
    if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { break }
    Start-Sleep -Milliseconds 500
}
$warmScript = @'
$ErrorActionPreference = "Continue"
$log = "D:\workspace\AI-RAGFinance\finrag-saturn\data\ollama-warmup.out.log"
$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline) {
    try {
        $body = '{"model":"bge-m3","input":"warmup","keep_alive":-1,"options":{"num_gpu":0}}'
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/embed" -Method Post `
            -Body $body -ContentType "application/json" -TimeoutSec 120 | Out-Null
        "embedding warmup ok $(Get-Date -Format o)" | Out-File -Append -Encoding utf8 $log
        exit 0
    } catch {
        Start-Sleep -Seconds 2
    }
}
"embedding warmup timeout $(Get-Date -Format o)" | Out-File -Append -Encoding utf8 $log
'@
# Launch via -EncodedCommand, NOT -Command. PS 5.1 Start-Process does not
# quote ArgumentList entries, so an inline script loses its inner double
# quotes at the child's argv layer ("Continue" -> bare Continue, JSON body
# -> stripped) and the child silently no-ops (empty stderr, no log line -
# measured live 2026-11-21; no historical "embedding warmup ok" line ever
# exists: boot-time bge-m3 residency actually came from
# OLLAMA_KEEP_ALIVE=-1 plus the first app embed, not from this warmup).
# Base64 UTF-16LE is the standard transport-safe fix; script text unchanged.
$enc = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($warmScript))
Start-Process -FilePath "powershell.exe" `
    -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $enc) `
    -WindowStyle Hidden
Write-Host "Ollama starting on http://127.0.0.1:11434 (embedding warmed CPU-pinned; LLM warmed by start-warmup.ps1)"
