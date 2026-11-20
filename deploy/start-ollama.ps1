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

# Wait for the server, then warm ONLY the embedding model in the background.
# R4/T3（R3 验收报告 §4-O1）：6GB 显存下 `ollama run qwen2.5-8k` 预热会把
# LLM 钉在显存（OLLAMA_KEEP_ALIVE=-1），bge-m3 无法驻留、接入期 embedding
# 超时，且预热客户端自身卡死不释放。接入窗口只预热 embedding；生成模型
# 在首次问答时按需冷加载（实测约 30-70s），绝不在启动期抢显存。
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
        $body = '{"model":"bge-m3","input":"warmup"}'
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
Start-Process -FilePath "powershell.exe" `
    -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $warmScript) `
    -WindowStyle Hidden
Write-Host "Ollama starting on http://127.0.0.1:11434 (embedding warmup only; LLM loads on first QA)"
