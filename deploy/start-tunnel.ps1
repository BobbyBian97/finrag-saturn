# FinRAG Saturn tunnel daemon (T0-6): reverse SSH tunnel to the Tencent server
# with exponential-backoff reconnect, log rotation and idempotent start.
#
# Started hidden by deploy\start-local.ps1 (or manually / via scheduled task):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-tunnel.ps1
# Log: data\tunnel.log (rotated, only recent lines are kept)
#
# Reconnect policy: 5s -> 10s -> 20s -> ... -> 300s cap (doubling); the backoff
# resets to 5s once a connection has stayed up for >= 60s (stable connection).
# Idempotent: exits cleanly when another daemon or an existing tunnel ssh is
# already running (matches the -R forward signature used by both the new daemon
# and the legacy data\run-tunnel.bat loop).
$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$ssh = "C:\Program Files\Git\usr\bin\ssh.exe"
$key = Join-Path $env:USERPROFILE ".ssh\tencent_aimonitor2"
$logDir = Join-Path $root "data"
$log = Join-Path $logDir "tunnel.log"
$forward = "127.0.0.1:8501:127.0.0.1:8501"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# --- Idempotency: another daemon process or a live tunnel ssh wins. ---
$dupDaemon = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like "*start-tunnel.ps1*" }
$tunnelSsh = Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
    Where-Object { $_.CommandLine -like "*-R $forward*" }
if ($dupDaemon -or $tunnelSsh) {
    Write-Host "tunnel already running (daemon=$([bool]$dupDaemon) ssh=$([bool]$tunnelSsh)); nothing to do"
    exit 0
}

function Write-TunnelLog([string]$message) {
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $log -Value "$stamp $message"
}

function Rotate-TunnelLog([int]$keep = 500, [int]$limit = 2000) {
    if (-not (Test-Path $log)) { return }
    $lines = @(Get-Content -Path $log -ErrorAction SilentlyContinue)
    if ($lines.Count -gt $limit) {
        $lines | Select-Object -Last $keep | Set-Content -Path $log -Encoding ascii
        Write-TunnelLog "log rotated: kept last $keep lines"
    }
}

$backoff = 5
$maxBackoff = 300
$stableSeconds = 60

Write-TunnelLog "tunnel daemon starting (pid $PID)"

while ($true) {
    Write-TunnelLog "connecting"
    $startedAt = Get-Date
    & $ssh -N -T -o BatchMode=yes -o ExitOnForwardFailure=yes `
        -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes `
        -o ConnectTimeout=15 -o ConnectionAttempts=3 `
        -i $key -p 6122 -R $forward ubuntu@43.155.213.22 `
        2>> $log
    $code = $LASTEXITCODE
    $held = ((Get-Date) - $startedAt).TotalSeconds
    if ($held -ge $stableSeconds) {
        $backoff = 5
        Write-TunnelLog "tunnel exited ($code) after $([int]$held)s; backoff reset to ${backoff}s"
    } else {
        Write-TunnelLog "tunnel exited ($code) after $([int]$held)s; retry in ${backoff}s"
    }
    Rotate-TunnelLog
    Start-Sleep -Seconds $backoff
    $backoff = [Math]::Min($backoff * 2, $maxBackoff)
}
