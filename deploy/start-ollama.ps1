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
# T0-5 首 token：问答链路每问先调 bge-m3 嵌入、再调 qwen 生成。默认单模型
# 驻留会让两次调用互相换出（每次换载 6-10s）。保持两模型同时驻留，代价是
# 6GB 显存下 qwen 略降 GPU 占比，但消除换载等待。
$env:OLLAMA_MAX_LOADED_MODELS = "2"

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
