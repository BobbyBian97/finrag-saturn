# FinRAG Saturn logon autostart registration (T0-6).
# Registers a per-user Windows scheduled task that runs deploy\start-local.ps1
# at logon - same convention as the existing FinRAG-MinIO task. Idempotent:
# re-running while the task exists is a no-op. The -Uninstall switch removes it.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1 -Uninstall
#
# HONEST SLA NOTE: unattended availability is DEMO-GRADE. Everything (WSL
# autostart, Streamlit, API, tunnel) depends on this Windows user logging in;
# a reboot that sits at the login screen keeps the demo offline. Cloud
# migration is the real fix (see the production readiness plan).
param([switch]$Uninstall)

$ErrorActionPreference = "Continue"
$root = "D:\workspace\AI-RAGFinance\finrag-saturn"
$taskName = "FinRAG-Saturn-Local"
$script = Join-Path $root "deploy\start-local.ps1"
$uninstaller = Join-Path $root "deploy\install-autostart.ps1"
# Repo path contains no spaces, so no inner quoting is needed for schtasks /TR.
$action = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script"

function Test-TaskInstalled {
    $output = schtasks /query /tn $taskName 2>&1
    return ($LASTEXITCODE -eq 0)
}

if ($Uninstall) {
    if (Test-TaskInstalled) {
        schtasks /delete /tn $taskName /f
        if ($LASTEXITCODE -eq 0) {
            Write-Host "removed scheduled task: $taskName"
            exit 0
        }
        Write-Host "failed to remove scheduled task: $taskName"
        exit 1
    }
    Write-Host "scheduled task not installed: $taskName (nothing to do)"
    exit 0
}

if (Test-TaskInstalled) {
    Write-Host "scheduled task already installed: $taskName (no changes made)"
} else {
    # Per-user logon task; no admin elevation required.
    schtasks /create /tn $taskName /tr $action /sc onlogon
    if ($LASTEXITCODE -ne 0) {
        Write-Host "failed to create scheduled task: $taskName"
        exit 1
    }
    Write-Host "registered scheduled task: $taskName (logon trigger)"
}

Write-Host ""
Write-Host "verify with:"
Write-Host "  schtasks /query /tn $taskName /v /fo list"
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File $root\deploy\healthcheck.ps1"
Write-Host "remove with:"
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File $uninstaller -Uninstall"
Write-Host "note: unattended availability is demo-grade (depends on Windows logon)."
