# FinRAG-Saturn controlled power drill (containerized stack):
# wsl --shutdown -> keepalive re-boot -> poll until the 17 Quadlet units are
# active and the API/public/admin edges answer again inside WSL. Then:
# healthcheck.ps1 (Windows layer: Ollama, portproxy, edges) -> portproxy
# refresh if the WSL IP changed (re-runs setup-network.ps1 when elevated).
# Writes a timeline report to <finrag-saturn-local>\data\experiments\t1\
# power-drill-<ts>.md.
#
# Windows-native Ollama is NOT affected (only WSL restarts); maxkb and other
# unrelated containers are not touched by this drill.
# Refuses to run without -Confirm, and refuses to shutdown a stack that is
# not currently healthy (drill only, never a repair tool).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\t1-power-drill.ps1 -Confirm
param([switch]$Confirm)
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"
$TS = Get-Date -Format "yyyyMMdd-HHmmss"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "_paths.ps1")
$local = Get-FinragLocalRoot -RepoRoot $root
$report = Join-Path $local "data\experiments\t1\power-drill-$TS.md"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $report) | Out-Null
$healthcheck = Join-Path $PSScriptRoot "healthcheck.ps1"
$wslRepo = ConvertTo-WslPath $root

$units = @("finrag-pg", "finrag-qdrant", "finrag-meili", "finrag-valkey",
           "finrag-xinference", "finrag-minio", "finrag-ollama-bridge",
           "finrag-api", "finrag-worker", "finrag-qa", "finrag-admin",
           "finrag-caddy", "finrag-tunnel", "finrag-prometheus",
           "finrag-grafana", "finrag-loki", "finrag-promtail")

if (-not $Confirm) {
    Write-Host "This script runs `wsl --shutdown`. Re-run with -Confirm to proceed."
    exit 1
}
if (-not (Test-Path $healthcheck)) { Write-Host "healthcheck.ps1 not found"; exit 1 }

$timeline = @()
$t0 = Get-Date
function Stamp([string]$milestone) {
    $dt = ((Get-Date) - $script:t0).TotalSeconds
    $script:timeline += ("+{0,6:N1}s  {1}" -f $dt, $milestone)
    Write-Host ("[+{0,6:N1}s] {1}" -f $dt, $milestone)
}

function Wsl-ActiveUnits {
    $out = @(& wsl.exe -d $DISTRO -u root -- systemctl is-active @($units | ForEach-Object { "$_.service" }) 2>$null)
    return @($out | Where-Object { "$_" -eq "active" }).Count
}
function Wsl-HttpOk([string]$Url) {
    & wsl.exe -d $DISTRO -u root -- curl -fsS --max-time 3 $Url 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}
function Wsl-StackHealthy {
    return ((Wsl-ActiveUnits) -ge 16) -and
        (Wsl-HttpOk "http://127.0.0.1:8010/healthz") -and
        (Wsl-HttpOk "http://127.0.0.1:8088/_stcore/health") -and
        (Wsl-HttpOk "http://127.0.0.1:8089/")
}

# ---- 0) refuse to drill a broken stack -------------------------------------
& wsl.exe -d $DISTRO -u root -- bash -lc "cd '$wslRepo' && bash deploy/healthcheck.sh" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "pre-check FAILED: deploy/healthcheck.sh did not pass; not drilling."
    exit 1
}
Write-Host "pre-check OK: WSL stack healthcheck passed."

# ---- 1) controlled power cut ------------------------------------------------
Stamp "wsl --shutdown issued (all WSL containers stop; API/QA/admin/tunnel down)"
& wsl.exe --shutdown | Out-Null
$tDown = Get-Date
Stamp "WSL VM fully stopped; outage window starts here"
Start-Sleep -Seconds 2
$wslHolder = Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*sleep infinity*" }
if (-not $wslHolder) {
    Start-Process -FilePath "wsl.exe" `
        -ArgumentList @("-d", $DISTRO, "-u", "root", "--", "sleep", "infinity") `
        -WindowStyle Hidden
    Stamp "keepalive client started (WSL cold boot begins)"
} else {
    Stamp "keepalive client already present; not spawning a second one"
}

# ---- 2) poll until everything is back ----------------------------------------
$vmAt = $null; $unitsAt = $null; $healthyAt = $null
# 5400rpm HDD 冷启实测 17–41 分钟（R7）；15 分钟窗口必然误判失败。
$deadline = (Get-Date).AddMinutes(45)
while ((Get-Date) -lt $deadline) {
    if (-not $vmAt) {
        & wsl.exe -d $DISTRO -u root -- true 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $vmAt = Get-Date; Stamp "WSL VM responding to first command" }
    }
    if ($vmAt -and -not $unitsAt) {
        $n = Wsl-ActiveUnits
        if ($n -ge 17) { $unitsAt = Get-Date; Stamp "17 Quadlet units active" }
    }
    if ($unitsAt -and -not $healthyAt) {
        if (Wsl-StackHealthy) { $healthyAt = Get-Date; Stamp "API/QA/admin edges healthy (systemd auto-start)" }
    }
    if ($healthyAt) { break }
    Start-Sleep -Seconds 5
}

# ---- 3) Windows-side verification -------------------------------------------
$conn = @()
$proxyFixed = $false
$wslIps = (& wsl.exe -d $DISTRO -u root -- hostname -I 2>$null) -split '\s+'
$wslIp = @($wslIps | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' }) | Select-Object -First 1
$proxy = @(& netsh.exe interface portproxy show v4tov4 2>$null)
$p8089 = @($proxy | Where-Object { $_ -match '^0\.0\.0\.0\s+8089\s+' }) | Select-Object -First 1
$proxyStale = [bool](-not ($p8089 -and $wslIp -and ($p8089 -match [regex]::Escape($wslIp))))
if ($proxyStale) {
    Stamp "portproxy 8089 is stale after reboot (current WSL IP $wslIp)"
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass `
            -File (Join-Path $PSScriptRoot "network\setup-network.ps1") | Out-Null
        if ($LASTEXITCODE -eq 0) { $proxyFixed = $true; Stamp "setup-network.ps1 re-ran OK (portproxy refreshed)" }
        else { Stamp "setup-network.ps1 FAILED" }
    } else {
        Stamp "portproxy refresh needs admin: run deploy\network\setup-network.ps1 elevated"
    }
} else {
    Stamp "portproxy 8089 already points at $wslIp"
}

Stamp "running healthcheck.ps1"
$hcOut = & powershell -NoProfile -ExecutionPolicy Bypass -File $healthcheck 2>&1
$hcExit = $LASTEXITCODE
$hcPass = ($hcExit -eq 0)
if ($hcPass) { Stamp "healthcheck PASS" } else { Stamp "healthcheck FAILED" }

$tEnd = Get-Date
$coreSec = if ($healthyAt) { ($healthyAt - $t0).TotalSeconds } else { -1 }
$outageSec = if ($healthyAt) { ($healthyAt - $tDown).TotalSeconds } else { -1 }
$drillOk = ($healthyAt -and $hcPass)

# ---- 4) report ----------------------------------------------------------------
$goal = if ($outageSec -le 1800) { "meets" } else { "EXCEEDS" }
$tl = ($timeline | ForEach-Object { "- $_" })
@(
"# FinRAG-Saturn power drill report (containerized stack)",
"",
"- run: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  result: $(if ($drillOk) { 'PASS' } else { 'FAIL' })",
"- scenario: wsl --shutdown (full VM cold stop) -> keepalive reboot -> systemd/Quadlet auto-start",
"- outage window (VM stopped -> 17 units + API/edges healthy): $([math]::Round($outageSec,1)) s ($goal the <= 1800 s goal)",
"- total wall clock incl. pre-check/shutdown/healthcheck: $([math]::Round(($tEnd - $t0).TotalSeconds,1)) s",
"",
"## Timeline",
"",
$tl,
"",
"## Post-drill notes",
"",
"- Windows-native Ollama never stopped (not part of the WSL VM).",
"- portproxy after boot: $(if ($proxyStale) { if ($proxyFixed) { 'refreshed by setup-network.ps1' } else { 'STALE - run setup-network.ps1 elevated' } } else { 'already current' }).",
"- healthcheck.ps1: $(if ($hcPass) { 'PASS' } else { 'FAIL (see console)' }).",
"",
"$(if ($drillOk) { '**Overall: PASS - stack self-recovered**' } else { '**Overall: FAIL - see timeline**' })"
) | Set-Content -Path $report -Encoding utf8

Write-Host ""
Write-Host $hcOut
Write-Host ""
Get-Content -Path $report | Write-Host
Write-Host "report: $report"
if ($drillOk) { exit 0 } else { exit 1 }
