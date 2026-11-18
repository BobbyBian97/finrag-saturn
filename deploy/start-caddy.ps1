# FinRAG Saturn Caddy edge starter (T1): runs deploy\caddy\Caddyfile with
# data\bin\caddy.exe, detached and hidden, logging to data\caddy.*.log.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\start-caddy.ps1
#
# Idempotent: when $PublicPort (8088) is already listening the edge is
# considered up and the script exits without touching anything.
# The Caddyfile is resolved next to THIS script (deploy\caddy\Caddyfile),
# so running the live-repo copy or a worktree copy each uses its own
# adjacent config; binary and logs always live in the live repo data\ dir.
# Rollback: stop the process owning port 8088 (see deploy\caddy\README.md).
param([int]$PublicPort = 8088)
$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$bin = Join-Path $root "data\bin\caddy.exe"
$config = Join-Path $PSScriptRoot "caddy\Caddyfile"
$logDir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (-not (Test-Path $bin)) {
    Write-Host "caddy.exe not found at $bin; download it first (deploy\caddy\README.md)"
    exit 1
}
if (-not (Test-Path $config)) {
    Write-Host "Caddyfile not found at $config"
    exit 1
}

$listener = Get-NetTCPConnection -LocalPort $PublicPort -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host "Caddy edge already listening on $PublicPort; nothing to do"
    exit 0
}

Start-Process -FilePath $bin `
    -ArgumentList @("run", "--config", $config, "--adapter", "caddyfile") `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir "caddy.out.log") `
    -RedirectStandardError (Join-Path $logDir "caddy.err.log")
Start-Sleep -Seconds 3

$listener = Get-NetTCPConnection -LocalPort $PublicPort -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host "Caddy edge started on $PublicPort/$($PublicPort + 1); logs: data\caddy.out.log, data\caddy.err.log"
} else {
    Write-Host "Caddy edge failed to listen on $PublicPort; check data\caddy.err.log"
    exit 1
}
