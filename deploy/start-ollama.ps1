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
# 注（T0-5 实测）：6GB 显存下不要设置 OLLAMA_MAX_LOADED_MODELS=2——双模型
# 同时驻留会把 qwen 挤成纯 CPU（实测 105s/次），比单模型换载（~20s）更差。

Start-Process -FilePath $ollama -ArgumentList @("serve") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "ollama.out.log") `
    -RedirectStandardError (Join-Path $logDir "ollama.err.log")

# Wait for the server, then warm the model in the background so the first
# user question does not pay the (slow HDD) model load time.
for ($i = 0; $i -lt 30; $i++) {
    if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { break }
    Start-Sleep -Milliseconds 500
}
Start-Process -FilePath $ollama -ArgumentList @("run", "qwen2.5-8k", "你好") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "ollama-warmup.out.log") `
    -RedirectStandardError (Join-Path $logDir "ollama-warmup.err.log")
Write-Host "Ollama starting on http://127.0.0.1:11434 (model warmup in background)"
