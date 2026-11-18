# FinRAG Saturn Caddy edge starter (T1): runs deploy\caddy\Caddyfile with
# data\bin\caddy.exe, detached and hidden, logging to data\caddy.*.log.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-caddy.ps1
#
# Idempotent: the edge is up only when BOTH edge ports are listening
# ($PublicPort 8088 and $PublicPort+1 8089 share one Caddy process, so a
# single-port check both missed a half-dead edge and would have started a
# doomed second process that cannot bind the busy port).
# The Caddyfile is resolved next to THIS script (deploy\caddy\Caddyfile),
# so running the live-repo copy or a worktree copy each uses its own
# adjacent config; binary and logs always live in the live repo data\ dir.
# Caddy writes its autosave/PKI state under %AppData%\Caddy; the child
# process gets a redirected AppData so that state lands on D: too.
# Rollback: stop the process owning port 8088 (see deploy\caddy\README.md).
param([int]$PublicPort = 8088)
$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$bin = Join-Path $root "data\bin\caddy.exe"
$config = Join-Path $PSScriptRoot "caddy\Caddyfile"
$logDir = Join-Path $root "data"
$adminPort = $PublicPort + 1
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (-not (Test-Path $bin)) {
    Write-Host "caddy.exe not found at $bin; download it first (deploy\caddy\README.md)"
    exit 1
}
if (-not (Test-Path $config)) {
    Write-Host "Caddyfile not found at $config"
    exit 1
}

$pubListener = Get-NetTCPConnection -LocalPort $PublicPort -State Listen -ErrorAction SilentlyContinue
$admListener = Get-NetTCPConnection -LocalPort $adminPort -State Listen -ErrorAction SilentlyContinue
if ($pubListener -and $admListener) {
    Write-Host "Caddy edge already listening on $PublicPort and $adminPort; nothing to do"
    exit 0
}
if ($pubListener -or $admListener) {
    Write-Host "Caddy edge half-up ($PublicPort=$([bool]$pubListener), $adminPort=$([bool]$admListener)); stop the existing process and re-run this script"
    exit 1
}

# Caddy's data dir on Windows is %AppData%\Caddy; override it for the child
# only so runtime state stays on D: (no C: drive writes).
$caddyData = Join-Path $logDir "caddy-data"
New-Item -ItemType Directory -Force -Path $caddyData | Out-Null
$prevAppData = $env:AppData
$env:AppData = $caddyData
try {
    Start-Process -FilePath $bin `
        -ArgumentList @("run", "--config", $config, "--adapter", "caddyfile") `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "caddy.out.log") `
        -RedirectStandardError (Join-Path $logDir "caddy.err.log")
} finally {
    $env:AppData = $prevAppData
}
Start-Sleep -Seconds 3

$pubListener = Get-NetTCPConnection -LocalPort $PublicPort -State Listen -ErrorAction SilentlyContinue
$admListener = Get-NetTCPConnection -LocalPort $adminPort -State Listen -ErrorAction SilentlyContinue
if ($pubListener -and $admListener) {
    Write-Host "Caddy edge started on $PublicPort/$adminPort; logs: data\caddy.out.log, data\caddy.err.log"
} else {
    Write-Host "Caddy edge failed to listen on both ports ($PublicPort=$([bool]$pubListener), $adminPort=$([bool]$admListener)); check data\caddy.err.log"
    exit 1
}
