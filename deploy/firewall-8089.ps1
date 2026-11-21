# FinRAG-Saturn 3c: open the admin-console port 8089 for the LAN only.
#
# The admin console is served by Caddy on 8089 (LAN devices reach it through
# the host firewall). This rule NEVER widens to the public internet: the
# remote address is restricted to the private IPv4 subnet(s) auto-detected
# from physical adapters, and "Any"/"0.0.0.0/0" are hard refusals.
#
# Usage (elevated PowerShell):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\firewall-8089.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\firewall-8089.ps1 -Remove
# Options:
#   -Remove         delete the rule (rollback; no subnet detection needed)
#   -ExtraSubnets   additional CIDRs to allow (e.g. "192.168.31.0/24"),
#                   validated against the same Any/0.0.0.0/0 refusal
# Idempotent: a re-run removes the same-name rule first, then re-creates it
# with the freshly detected subnets (so a changed LAN is picked up).
# Verification: the rule is read back (action/port/addresses/profile) after
# creation and printed; nothing is written outside Windows Firewall.
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 parses BOM-less
# .ps1 files as ANSI (GBK on this host), which silently corrupts non-ASCII
# string literals into parser errors - repo convention is English output.
param(
    [switch]$Remove,
    [int]$Port = 8089,
    [string[]]$ExtraSubnets = @()
)
$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

$RuleName = "FinRAG-Saturn Admin 8089 (LAN)"

# --- elevation check --------------------------------------------------------
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Administrator privileges required: open an elevated PowerShell and re-run this script"
    exit 1
}

function Remove-Rule {
    $existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    if ($existing) {
        $existing | Remove-NetFirewallRule
        Write-Host "[firewall] removed rule: $RuleName"
        return $true
    }
    Write-Host "[firewall] rule not present (nothing to remove): $RuleName"
    return $false
}

if ($Remove) {
    $changed = Remove-Rule
    $left = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    if ($left) { Write-Error "rollback failed: rule still exists"; exit 1 }
    Write-Host "[firewall] rollback done (removed=$changed)"
    exit 0
}

# --- refuse unsafe remote addresses ----------------------------------------
$forbidden = @("Any", "0.0.0.0/0", "*", "")
$check = @($ExtraSubnets) | Where-Object { $forbidden -contains $_ }
if ($check) {
    Write-Error "refusing unsafe remote scope (Any / 0.0.0.0/0): $($check -join ', ')"
    exit 1
}

# --- subnet helpers ---------------------------------------------------------
function Test-PrivateIp([string]$ip) {
    $b = ([System.Net.IPAddress]::Parse($ip)).GetAddressBytes()
    return ($b[0] -eq 10) -or
        ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or
        ($b[0] -eq 192 -and $b[1] -eq 168)
}

function ConvertTo-Cidr([string]$ip, [int]$prefix) {
    # (ip, prefix) -> network address CIDR, e.g. 192.168.1.37/24 -> 192.168.1.0/24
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

# --- auto-detect private subnets on physical adapters ----------------------
# Excluded: loopback, link-local 169.254.*, and virtual adapters by alias
# (vEthernet (WSL), vEthernet (Hyper-V), Default Switch, Loopback ...).
$detect = Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
    ($_.IPAddress -notlike "127.*") -and
    ($_.IPAddress -notlike "169.254*") -and
    ($_.InterfaceAlias -notlike "vEthernet*") -and
    ($_.InterfaceAlias -notlike "Loopback*") -and
    (Test-PrivateIp $_.IPAddress)
}

$cidrs = @()
foreach ($addr in $detect) {
    $cidr = ConvertTo-Cidr $addr.IPAddress $addr.PrefixLength
    if ($cidrs -notcontains $cidr) { $cidrs += $cidr }
}
foreach ($extra in $ExtraSubnets) {
    if ($cidrs -notcontains $extra) { $cidrs += $extra }
}

if (-not $cidrs) {
    Write-Error "no private IPv4 subnet detected on physical adapters; refusing to create an unrestricted rule. Check the network or pass -ExtraSubnets explicitly"
    exit 1
}

# --- print planned parameters (for the delivery record) --------------------
Write-Host "[firewall] plan: DisplayName='$RuleName' Direction=Inbound Action=Allow Protocol=TCP LocalPort=$Port RemoteAddress=$($cidrs -join ',') Profile=Private,Domain"

# --- idempotent create ------------------------------------------------------
Remove-Rule | Out-Null
New-NetFirewallRule -DisplayName $RuleName `
    -Direction Inbound -Action Allow -Protocol TCP `
    -LocalPort $Port -RemoteAddress $cidrs `
    -Profile Private,Domain | Out-Null

# --- read back and verify ---------------------------------------------------
# Get-NetFirewallAddressFilter returns subnets as "net/dotted-mask"
# (e.g. 192.168.3.0/255.255.255.0) while the plan uses CIDR "net/prefix".
# Both are normalized to "net/prefix" before comparing so the read-back
# check verifies semantics, not storage spelling.
function ConvertTo-CanonicalSubnet([string]$net) {
    $parts = $net -split '/'
    if ($parts.Count -ne 2) { return $net }
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse($parts[0], [ref]$ip)) { return $net }
    $bytes = $ip.GetAddressBytes()
    if ($parts[1] -match '^\d+\.\d+\.\d+\.\d+$') {
        $prefix = 0
        foreach ($oct in ($parts[1] -split '\.')) {
            $prefix += ([Convert]::ToString([int]$oct, 2) -replace '0', '').Length
        }
    }
    elseif ($parts[1] -match '^\d+$') {
        $prefix = [int]$parts[1]
    }
    else { return $net }
    return ("{0}.{1}.{2}.{3}/{4}" -f $bytes[0], $bytes[1], $bytes[2], $bytes[3], $prefix)
}

$rule = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction Stop
$addrFilter = $rule | Get-NetFirewallAddressFilter
$portFilter = $rule | Get-NetFirewallPortFilter
$readBack = @($addrFilter.RemoteAddress)
Write-Host ("[firewall] read-back: Enabled={0} Action={1} Profile={2} Port={3} RemoteAddress={4}" -f `
    $rule.Enabled, $rule.Action, ($rule.Profile -join ','), ($portFilter.LocalPort -join ','), ($readBack -join ','))

if ($rule.Action -ne "Allow") { Write-Error "read-back verification failed: Action != Allow"; exit 1 }
if ($portFilter.LocalPort -notcontains "$Port") { Write-Error "read-back verification failed: port mismatch"; exit 1 }
$unsafe = $readBack | Where-Object { $forbidden -contains $_ }
if ($unsafe) { Write-Error "read-back verification failed: unsafe scope present ($($unsafe -join ','))"; exit 1 }
$readCanonical = @($readBack | ForEach-Object { ConvertTo-CanonicalSubnet $_ })
$wantCanonical = @($cidrs | ForEach-Object { ConvertTo-CanonicalSubnet $_ })
$missing = $wantCanonical | Where-Object { $readCanonical -notcontains $_ }
if ($missing) { Write-Error "read-back verification failed: subnet(s) missing ($($missing -join ','))"; exit 1 }

Write-Host "[firewall] OK: port $Port allowed for $($cidrs -join ',') (Private,Domain); no new public exposure"
