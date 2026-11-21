# FinRAG Saturn LLM warm-up runner (WP-2, final ruling b'' 2026-11-21).
# Purpose: load qwen2.5-8k into Ollama with keep_alive=-1 AFTER the boot chain
# is up, so the first real QA request does not pay the ~20-70s cold-load cost
# (first-token goal, decision doc: WP-2 shou-token 2026-11-21).
#
# WP-2 b'' scheme (ruling: WP-2 b'' final ruling, A1, 2026-11-21 evening):
#   bge-m3 is CPU-pinned by start-ollama.ps1 (num_gpu=0) and never claims
#   VRAM, so qwen2.5-8k can be GPU-resident alongside it (dual residency
#   via OLLAMA_MAX_LOADED_MODELS=2). This script warms the LLM only when the
#   GPU is actually free: a free-VRAM gate (nvidia-smi, default >= 4096 MiB)
#   skips warm-up - exit 0, NOT an error - when another service (e.g. ComfyUI,
#   observed leaving <= 833 MiB) holds the card. Measured states: idle free
#   ~4.9-5.9GB vs occupied <=833 MiB; qwen needs ~4.94GiB VRAM.
#
# NON-BLOCKING BY CONTRACT: the caller (start-local.ps1) launches this script
# detached via Start-Process and NEVER waits on it or checks its exit code.
# A failure here must never break the boot chain (e93e590 lesson: warming the
# LLM during the critical path once starved bge-m3 and wedged onboarding).
#
# Single attempt, no retry loops. Idempotent for the LLM part: when
# qwen2.5-8k is already resident (checked via GET /api/ps, the machine-
# readable "ollama ps") the generate warm-up is skipped and the script
# jumps straight to the embedder pin step below.
# It first polls the API /healthz (deadline 60s); if the API is not up the
# warm-up is skipped and logged - never run against a half-started stack.
# Warm-up call: POST /api/generate with the shortest prompt, num_predict=1,
# keep_alive=-1 (resident forever; OLLAMA_KEEP_ALIVE=-1 already set by
# start-ollama.ps1). Hard timeout 180s via Invoke-RestMethod -TimeoutSec
# (measured cold load 100.4s; comfortable margin).
#
# FINAL STEP - ensure bge-m3 CPU pin (measured necessity, 2026-11-21):
# loading qwen with default options EVICTS a CPU-resident bge-m3 in
# Ollama 0.5.7 (silent at INFO level; ps shows qwen alone after the warm).
# Pinning bge-m3 AFTER qwen is resident, however, coexists stably
# (qwen GPU + bge-m3 CPU, both keep_alive=-1). So this script ends by
# re-sending the num_gpu=0 pin embed whenever bge-m3 is missing or has
# size_vram>0, making the boot chain self-heal into the b'' dual-residency
# state regardless of eviction order. Runs in every path (skip, gate
# closed, gate open, already resident): the CPU pin needs no VRAM.
#
# PS 5.1 compatible. Logs are append-only and ASCII-only (no GBK pitfalls):
#   data\ollama-llm-warmup.out.log  - progress lines
#   data\ollama-llm-warmup.err.log  - failures (non-fatal by contract)
# (Distinct from start-ollama.ps1's data\ollama-warmup.* embedding logs -
# never share files across concurrent writers.)
# Run manually (boot chain never passes -MinFreeMiB; the switch exists for
# testing the skip path only):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-warmup.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-warmup.ps1 -MinFreeMiB 999999
param([int]$MinFreeMiB = 4096)

$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$outLog = Join-Path $logDir "ollama-llm-warmup.out.log"
$errLog = Join-Path $logDir "ollama-llm-warmup.err.log"
$ollamaBase = "http://127.0.0.1:11434"

function Write-WarmLog([string]$Path, [string]$Message) {
    # Timestamp + message, ASCII-forced (log readers must never hit GBK mojibake).
    $safe = ($Message -replace '[^\x20-\x7E]', '?')
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $safe
    Add-Content -Path $Path -Value $line -Encoding ascii
}

# 1) Wait for the FinRAG API on 8010 (deadline 60s, 2s poll). The boot chain
#    starts the API detached, so it may still be binding when we get here.
$apiReady = $false
$apiDeadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $apiDeadline) {
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:8010/healthz" -Method Get -TimeoutSec 2 | Out-Null
        $apiReady = $true
        break
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $apiReady) {
    Write-WarmLog $errLog "healthz not ready within 60s; warmup skipped (no retry)"
    Write-WarmLog $outLog "warmup aborted: api not ready"
    exit 1
}
Write-WarmLog $outLog "healthz ok (api ready)"

# 2) Idempotency for the LLM part: if qwen2.5-8k is already resident, skip
#    the generate warm-up (the bge-m3 pin step at the end still runs).
#    GET /api/ps is the same data "ollama ps" prints, but JSON-safe in PS 5.1.
$qwenResident = $false
try {
    $psResult = Invoke-RestMethod -Uri "$ollamaBase/api/ps" -Method Get -TimeoutSec 5
    foreach ($m in @($psResult.models)) {
        if ($m.name -like "qwen2.5-8k*") { $qwenResident = $true }
    }
    if ($qwenResident) {
        Write-WarmLog $outLog "qwen2.5-8k already resident; skipping llm warmup"
    } else {
        Write-WarmLog $outLog "qwen2.5-8k not resident; proceeding to warm up"
    }
} catch {
    # Idempotency check is best-effort: on error fall through and warm anyway
    # (a warm call on an already-resident model is cheap and harmless).
    Write-WarmLog $errLog "api/ps check failed; continuing: $($_.Exception.Message)"
}

if (-not $qwenResident) {
    # 3) Free-VRAM gate (WP-2 b'', 2026-11-21): warm the LLM ONLY when the
    #    GPU can actually hold it (~4.94GiB). Measured: idle free ~4.9-5.9GB
    #    vs ComfyUI-occupied <=833 MiB. Below threshold, or nvidia-smi
    #    missing / failing / unparseable -> skip the generate and fall
    #    through to the pin step (fail-safe: better no warm-up than a
    #    pure-CPU qwen that thrashes the resident models).
    $freeMiB = 0
    $gateKnown = $false
    try {
        $smiOut = & nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>$null
        if ($smiOut) {
            $firstLine = ([string](@($smiOut)[0])).Trim()
            if ($firstLine) {
                $gateKnown = [int]::TryParse($firstLine, [ref]$freeMiB)
            }
        }
    } catch {
        $gateKnown = $false
    }
    if (-not $gateKnown) {
        Write-WarmLog $errLog "vram check failed; skip llm warmup"
    } elseif ($freeMiB -lt $MinFreeMiB) {
        Write-WarmLog $outLog ("vram free {0} MiB < {1} MiB; skip llm warmup (gpu busy)" -f $freeMiB, $MinFreeMiB)
    } else {
        Write-WarmLog $outLog ("vram free {0} MiB >= {1} MiB; gate open" -f $freeMiB, $MinFreeMiB)

        # 4) Single warm-up generate call (hard timeout 180s). Failure only
        #    logs; exit 1 keeps the old signal semantics (caller ignores it).
        $body = '{"model":"qwen2.5-8k","prompt":"hi","stream":false,"keep_alive":-1,"options":{"num_predict":1}}'
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        try {
            Invoke-RestMethod -Uri "$ollamaBase/api/generate" -Method Post `
                -Body $body -ContentType "application/json" -TimeoutSec 180 | Out-Null
            $sw.Stop()
            Write-WarmLog $outLog ("llm warmup ok seconds={0}" -f [math]::Round($sw.Elapsed.TotalSeconds, 1))
        } catch {
            $sw.Stop()
            Write-WarmLog $errLog ("llm warmup failed after seconds={0}: {1}" -f [math]::Round($sw.Elapsed.TotalSeconds, 1), $_.Exception.Message)
            exit 1
        }
    }
}

# 5) Ensure the bge-m3 CPU pin (see header). Runs in every path. Fresh /api/ps
#    read: the generate above may just have evicted the boot-time pin.
#    Re-pin condition: bge-m3 absent OR size_vram>0 (GPU layers claimed).
#    CPU-only pin, needs no VRAM; single attempt, hard timeout 120s.
$embedPinned = $false
try {
    $psResult2 = Invoke-RestMethod -Uri "$ollamaBase/api/ps" -Method Get -TimeoutSec 5
    foreach ($m in @($psResult2.models)) {
        if ($m.name -like "bge-m3*" -and [long]$m.size_vram -eq 0) { $embedPinned = $true }
    }
} catch {
    Write-WarmLog $errLog "api/ps embedder check failed; will try pin anyway: $($_.Exception.Message)"
}
if ($embedPinned) {
    Write-WarmLog $outLog "bge-m3 cpu-pinned resident; nothing to do"
} else {
    Write-WarmLog $outLog "bge-m3 not cpu-pinned; re-pinning (num_gpu=0)"
    $pinBody = '{"model":"bge-m3","input":"warmup","keep_alive":-1,"options":{"num_gpu":0}}'
    $sw2 = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        Invoke-RestMethod -Uri "$ollamaBase/api/embed" -Method Post `
            -Body $pinBody -ContentType "application/json" -TimeoutSec 120 | Out-Null
        $sw2.Stop()
        Write-WarmLog $outLog ("bge-m3 cpu pin ok seconds={0}" -f [math]::Round($sw2.Elapsed.TotalSeconds, 1))
    } catch {
        $sw2.Stop()
        Write-WarmLog $errLog ("bge-m3 cpu pin failed after seconds={0}: {1}" -f [math]::Round($sw2.Elapsed.TotalSeconds, 1), $_.Exception.Message)
        exit 1
    }
}
exit 0
