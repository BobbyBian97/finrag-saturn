# FinRAG Saturn tunnel daemon (T0-6): reverse SSH tunnel to the Tencent server
# with exponential-backoff reconnect, log rotation and idempotent start.
# T1: the LOCAL end of the forward is parameterized. Default 8088 routes the
# public path through the Caddy edge (security headers); -TargetPort 8501
# restores the legacy direct-to-Streamlit path (rollback):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-tunnel.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-tunnel.ps1 -TargetPort 8501
# Log: data\tunnel.log (rotated, only recent lines are kept)
#
# Reconnect policy: 5s -> 10s -> 20s -> ... -> 300s cap (doubling); the backoff
# resets to 5s once a connection has stayed up for >= 60s (stable connection).
# Idempotent: exits cleanly when another daemon is running or when ANY ssh
# already owns the server-side 127.0.0.1:8501 forward, whatever its local
# target port (prevents a stale old-target process being missed or double
# tunnels when switching targets). Switching targets therefore requires
# stopping the previous daemon + ssh first (see deploy\caddy\README.md).
param([int]$TargetPort = 8088)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$ssh = $env:FINRAG_SSH_EXE
if (-not $ssh) {
    $cmd = Get-Command ssh.exe -ErrorAction SilentlyContinue
    if ($cmd) { $ssh = $cmd.Source }
}
if (-not $ssh -and (Test-Path (Join-Path $env:ProgramFiles "Git\usr\bin\ssh.exe"))) {
    $ssh = Join-Path $env:ProgramFiles "Git\usr\bin\ssh.exe"
}
if (-not $ssh) {
    Write-Host "ssh.exe not found; install OpenSSH/Git or set FINRAG_SSH_EXE"
    exit 1
}
$key = $env:FINRAG_TUNNEL_KEY
if (-not $key) { $key = Join-Path $env:USERPROFILE ".ssh\finrag-tunnel-key" }
$logDir = Join-Path $root "data"
$log = Join-Path $logDir "tunnel.log"
$forward = "127.0.0.1:8501:127.0.0.1:$TargetPort"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# --- Idempotency: another daemon process or a live tunnel ssh wins. ---
$dupDaemon = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like "*start-tunnel.ps1*" }
$tunnelSsh = Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
    Where-Object { $_.CommandLine -match "-R\s+127\.0\.0\.1:8501:127\.0\.0\.1:\d+" }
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

Write-TunnelLog "tunnel daemon starting (pid $PID, local target $TargetPort)"

while ($true) {
    Write-TunnelLog "connecting (local target $TargetPort)"
    $startedAt = Get-Date
    & $ssh -N -T -o BatchMode=yes -o ExitOnForwardFailure=yes `
        -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes `
        -o ConnectTimeout=15 -o ConnectionAttempts=3 `
        -i $key -p 2222 -R $forward ubuntu@192.0.2.10 `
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
