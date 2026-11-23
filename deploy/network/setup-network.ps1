# FinRAG-Saturn Windows network setup (runs in the elevated logon task).
#
# Invoked by deploy\start-local.ps1 (the FinRAG-Saturn-Local scheduled task,
# RunLevel Highest) and runnable manually from an elevated PowerShell:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\network\setup-network.ps1
#
# WSL distros are per-user, so this cannot run from a SYSTEM task (SYSTEM
# never sees Ubuntu-22.04 and would wait forever). Admin rights are required
# for portproxy/firewall, which the Highest logon task provides.
#
# What it does (idempotent):
#   1. Starts WSL and waits for the Ubuntu-22.04 distro to answer.
#   2. Detects the WSL vEthernet (host-side gateway) IPv4 + prefix and the
#      WSL eth0 IPv4.
#   3. Rewrites the two portproxy entries:
#        0.0.0.0:8089              -> <wsl-eth0>:8089   (LAN admin edge)
#        <wsl-vethernet-ip>:11434  -> 127.0.0.1:11434   (containers -> Ollama)
#   4. Refreshes firewall rules: invokes deploy\firewall-8089.ps1 (LAN
#      subnets only) and owns "FinRAG-Saturn Ollama 11434 (WSL)" whose
#      remote scope is the WSL NAT subnet only.
#   5. Appends every run to <local>\logs\network-setup.log.
#
# The WSL IP may change across boots; this script must run after every
# Windows start (and after a manual `wsl --shutdown`). It never touches
# unrelated portproxy entries or firewall rules.
#
# Keep this file ASCII-only (Windows PowerShell 5.1 parses BOM-less scripts
# as ANSI/GBK on this host).
param(
    [string]$Distro = "Ubuntu-22.04"
)
$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $repoRoot "deploy\_paths.ps1")
$localRoot = Get-FinragLocalRoot -RepoRoot $repoRoot
$logDir = Join-Path $localRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "network-setup.log"

function Write-Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding ascii
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    Write-Log "FATAL: administrator privileges required (run via the elevated logon task or an admin shell)"
    exit 1
}

function ConvertTo-Cidr([string]$ip, [int]$prefix) {
    $bytes = ([System.Net.IPAddress]::Parse($ip)).GetAddressBytes()
    $mask = @(0, 0, 0, 0)
    for ($i = 0; $i -lt 4; $i++) {
        if ($prefix -ge 8 * ($i + 1)) { $mask[$i] = 255 }
        elseif ($prefix -gt 8 * $i) {
            $bits = $prefix - 8 * $i
            $mask[$i] = [int](256 - [math]::Pow(2, 8 - $bits))
        }
    }
    $net = @(0, 0, 0, 0)
    for ($i = 0; $i -lt 4; $i++) { $net[$i] = $bytes[$i] -band $mask[$i] }
    return ("{0}.{1}.{2}.{3}/{4}" -f $net[0], $net[1], $net[2], $net[3], $prefix)
}

# --- 1. start WSL and wait ---------------------------------------------------
Write-Log "starting WSL distro $Distro"
$wslUp = $false
for ($i = 0; $i -lt 60; $i++) {
    & wsl.exe -d $Distro -u root -- true 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $wslUp = $true; break }
    Start-Sleep -Seconds 2
}
if (-not $wslUp) {
    Write-Log "FATAL: WSL distro $Distro did not answer within 120s"
    exit 1
}
Write-Log "WSL distro is up"

# --- 2. detect addresses -----------------------------------------------------
$vEth = $null
for ($i = 0; $i -lt 30; $i++) {
    $vEth = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias -like "vEthernet (WSL*" } |
        Select-Object -First 1
    if ($vEth) { break }
    Start-Sleep -Seconds 2
}
if (-not $vEth) {
    Write-Log "FATAL: no IPv4 address on the vEthernet (WSL) adapter"
    exit 1
}
$hostSideIp = $vEth.IPAddress
$hostSideCidr = ConvertTo-Cidr $hostSideIp $vEth.PrefixLength
Write-Log "WSL host-side adapter: $hostSideIp/$($vEth.PrefixLength) ($hostSideCidr)"

$wslIp = $null
for ($i = 0; $i -lt 30; $i++) {
    $ips = (& wsl.exe -d $Distro -u root -- hostname -I 2>$null) -split '\s+'
    $candidate = @($ips | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' }) | Select-Object -First 1
    if ($candidate) { $wslIp = $candidate; break }
    Start-Sleep -Seconds 2
}
if (-not $wslIp) {
    Write-Log "FATAL: cannot detect the WSL eth0 IPv4 address"
    exit 1
}
Write-Log "WSL eth0: $wslIp"

# --- 3. portproxy ------------------------------------------------------------
$iphlpsvc = Get-Service -Name iphlpsvc -ErrorAction SilentlyContinue
if ($iphlpsvc) {
    try { Set-Service -Name iphlpsvc -StartupType Automatic } catch {}
    if ($iphlpsvc.Status -ne "Running") {
        try { Start-Service -Name iphlpsvc } catch {}
    }
}

function Set-PortProxy([string]$ListenAddress, [int]$ListenPort, [string]$ConnectAddress, [int]$ConnectPort) {
    & netsh.exe interface portproxy delete v4tov4 `
        "listenaddress=$ListenAddress" "listenport=$ListenPort" 2>$null | Out-Null
    & netsh.exe interface portproxy add v4tov4 `
        "listenaddress=$ListenAddress" "listenport=$ListenPort" `
        "connectaddress=$ConnectAddress" "connectport=$ConnectPort" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Log "FATAL: portproxy add failed ($ListenAddress`:$ListenPort -> $ConnectAddress`:$ConnectPort)"
        return $false
    }
    Write-Log "portproxy: $ListenAddress`:$ListenPort -> $ConnectAddress`:$ConnectPort"
    return $true
}

$ok = $true
if (-not (Set-PortProxy "0.0.0.0" 8089 $wslIp 8089)) { $ok = $false }
if (-not (Set-PortProxy $hostSideIp 11434 "127.0.0.1" 11434)) { $ok = $false }

# --- 4. firewall -------------------------------------------------------------
# 8089: LAN-only rule, re-created with freshly detected private subnets.
$fw8089 = Join-Path $repoRoot "deploy\firewall-8089.ps1"
if (Test-Path $fw8089) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $fw8089 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Log "WARNING: firewall-8089.ps1 failed (rule may be stale)"
    } else {
        Write-Log "firewall: 8089 LAN rule refreshed"
    }
} else {
    Write-Log "WARNING: deploy\firewall-8089.ps1 missing; 8089 rule not refreshed"
}

# 11434: reachable only from the WSL NAT subnet (containers -> Ollama).
$ollamaRule = "FinRAG-Saturn Ollama 11434 (WSL)"
Get-NetFirewallRule -DisplayName $ollamaRule -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $ollamaRule `
    -Direction Inbound -Action Allow -Protocol TCP `
    -LocalPort 11434 -RemoteAddress $hostSideCidr -Profile Any | Out-Null
$rule = Get-NetFirewallRule -DisplayName $ollamaRule -ErrorAction Stop
$addr = @(($rule | Get-NetFirewallAddressFilter).RemoteAddress |
    Where-Object { $_ -and $_ -notin @("Any", "0.0.0.0/0", "*") })
if ($rule.Action -ne "Allow" -or $rule.Enabled -ne "True" -or -not $addr) {
    Write-Log "WARNING: 11434 firewall read-back unexpected: Action=$($rule.Action) Enabled=$($rule.Enabled) Remote=$($addr -join ',')"
} else {
    Write-Log "firewall: 11434 inbound allowed, remote scope=$($addr -join ',') (WSL subnet)"
}

# --- 5. summary --------------------------------------------------------------
if (-not $ok) {
    Write-Log "FAILED: one or more portproxy entries could not be written"
    exit 1
}
Write-Log "OK: LAN 8089 -> ${wslIp}:8089; containers -> ${hostSideIp}:11434 -> Ollama; log: $logFile"
exit 0
