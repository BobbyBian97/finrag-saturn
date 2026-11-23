# FinRAG Saturn autostart registration.
#
# Also removes two obsolete tasks if present: FinRAG-Saturn-Network (SYSTEM
# cannot see a per-user WSL distro) and FinRAG-MinIO (MinIO is now the
# finrag-minio Quadlet unit, no longer a bat-launched container).
#
# Registers ONE scheduled task (idempotent; -Uninstall removes it):
#   FinRAG-Saturn-Local - per-user logon task, RunLevel Highest
#     -> deploy\start-local.ps1 (WSL keepalive, native Ollama, portproxy
#        refresh via deploy\network\setup-network.ps1, container units,
#        warm-up). RunLevel Highest lets the task write portproxy/firewall
#        entries without a UAC prompt.
#
# WHY NO SYSTEM TASK: WSL distributions are registered per Windows user, so a
# SYSTEM task cannot see (and hangs waiting for) this user's Ubuntu-22.04.
# Network setup therefore runs inside the elevated logon task. Windows start
# without logon still has no stack, so nothing is lost.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1 -Uninstall
#
# HONEST SLA NOTE: the logon task depends on this Windows user logging in.
# A reboot sitting at the login screen keeps the public entry offline.
param([switch]$Uninstall)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$localTask = "FinRAG-Saturn-Local"
$legacyNetworkTask = "FinRAG-Saturn-Network"
# Pre-containerization task that started MinIO from data\run-minio.bat; MinIO
# is now the finrag-minio Quadlet unit started by start-local.ps1.
$legacyMinioTask = "FinRAG-MinIO"
$startScript = Join-Path $root "deploy\start-local.ps1"
$uninstaller = Join-Path $root "deploy\install-autostart.ps1"
# Quote the script paths: clones may live under a path containing spaces.
$startAction = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$startScript`""

function Test-TaskInstalled([string]$Name) {
    $null = schtasks /query /tn $Name 2>&1
    return ($LASTEXITCODE -eq 0)
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if ($Uninstall) {
    $removed = 0
    foreach ($name in @($localTask, $legacyNetworkTask, $legacyMinioTask)) {
        if (Test-TaskInstalled $name) {
            if (-not (Test-Admin)) {
                Write-Host "admin required to remove task: $name"
                $failed = $true
                continue
            }
            schtasks /delete /tn $name /f | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "removed scheduled task: $name"
                $removed++
            } else {
                Write-Host "failed to remove scheduled task: $name"
                $failed = $true
            }
        } else {
            Write-Host "scheduled task not installed: $name (nothing to do)"
        }
    }
    if ($failed) { exit 1 }
    Write-Host "uninstall complete (removed=$removed)"
    exit 0
}

# --- 0. remove obsolete tasks ------------------------------------------------
# FinRAG-Saturn-Network: SYSTEM cannot see this user's WSL distro.
# FinRAG-MinIO: MinIO is now a Quadlet unit, not a bat-launched container.
$needAdmin = $false
foreach ($obsolete in @($legacyNetworkTask, $legacyMinioTask)) {
    if (-not (Test-TaskInstalled $obsolete)) { continue }
    if (-not (Test-Admin)) {
        Write-Host "admin required to remove obsolete task: $obsolete"
        $needAdmin = $true
        continue
    }
    schtasks /delete /tn $obsolete /f | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "removed obsolete task: $obsolete"
    } else {
        Write-Host "warning: failed to remove obsolete task: $obsolete"
    }
}

# --- 1. per-user logon task (highest privileges) ----------------------------
$task = $null
if (Test-TaskInstalled $localTask) {
    $task = Get-ScheduledTask -TaskName $localTask -ErrorAction SilentlyContinue
}
if ($task -and $task.Principal.RunLevel -eq "Highest") {
    Write-Host "scheduled task already installed: $localTask (Highest, no changes made)"
} elseif (-not (Test-Admin)) {
    Write-Host "NOT REGISTERED: $localTask with highest privileges (admin required)"
    Write-Host "  open an elevated PowerShell and re-run this script"
    $needAdmin = $true
} else {
    if ($task) {
        schtasks /delete /tn $localTask /f | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "failed to replace scheduled task: $localTask"
            exit 1
        }
        Write-Host "replacing $localTask to add highest privileges"
    }
    schtasks /create /tn $localTask /tr $startAction /sc onlogon /rl HIGHEST | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "failed to create scheduled task: $localTask"
        exit 1
    }
    Write-Host "registered scheduled task: $localTask (logon trigger, Highest)"
}

Write-Host ""
Write-Host "verify with:"
Write-Host "  schtasks /query /tn $localTask /v /fo list"
Write-Host "  netsh interface portproxy show v4tov4"
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File $root\deploy\healthcheck.ps1"
Write-Host "network log: <finrag-saturn-local>\logs\network-setup.log"
Write-Host "remove with:"
Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File $uninstaller -Uninstall"
if ($needAdmin) { exit 1 }
exit 0
