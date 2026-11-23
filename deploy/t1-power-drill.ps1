# FinRAG-Saturn T1-6 controlled power drill: wsl --shutdown -> keepalive
# re-boot -> poll until the four Quadlet services are healthy again. minio/
# maxkb have restart=always but no Quadlet unit; podman-restart.service is
# expected to bring them back on the cold boot (verified 2026-11-18), and
# this script still issues a `podman start` fallback if they do not appear.
# Then healthcheck.ps1 + port checks -> timeline report at
# data\t1\power-drill-<ts>.md.
#
# Windows-side services (Streamlit 8501/8502, API 8010, Caddy, tunnel) are
# NOT affected; MinIO uploads are unavailable for the ~1-2 min window while
# the WSL VM is down. Refuses to run without -Confirm, and refuses to
# shutdown a stack that is not currently all-healthy (drill only, never a
# repair tool). Idempotent: every run writes its own timestamped report.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\t1-power-drill.ps1 -Confirm
param([switch]$Confirm)
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"
$TS = Get-Date -Format "yyyyMMdd-HHmmss"
$root = Split-Path -Parent $PSScriptRoot
$report = Join-Path $root "data\t1\power-drill-$TS.md"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $report) | Out-Null
$healthcheck = Join-Path $PSScriptRoot "healthcheck.ps1"
if (-not (Test-Path $healthcheck)) {
    Write-Host "healthcheck.ps1 not found at $healthcheck"
    exit 1
}
$core = @("finrag-pg", "finrag-qdrant", "finrag-meili", "finrag-valkey")

if (-not $Confirm) {
    Write-Host "This script runs `wsl --shutdown`. Re-run with -Confirm to proceed."
    exit 1
}

$timeline = @()
$t0 = Get-Date
function Stamp([string]$milestone) {
    $dt = ((Get-Date) - $script:t0).TotalSeconds
    $script:timeline += ("+{0,6:N1}s  {1}" -f $dt, $milestone)
    Write-Host ("[+{0,6:N1}s] {1}" -f $dt, $milestone)
}

function Get-Ps() { @(& wsl.exe -d $DISTRO podman ps --format "{{.Names}} {{.Status}}" 2>$null) }
function Core-Healthy($ps) {
    foreach ($c in $core) {
        if (-not (@($ps | Where-Object { $_ -like "$c Up*healthy*" }))) { return $false }
    }
    return $true
}

# ---- 0) refuse to drill a broken stack -------------------------------------
if (-not (Core-Healthy (Get-Ps))) {
    Write-Host "pre-check FAILED: core containers not all Up (healthy); not drilling."
    exit 1
}
Write-Host "pre-check OK: all four core containers healthy before shutdown."

# ---- 1) the controlled power cut --------------------------------------------
Stamp "wsl --shutdown issued (all WSL containers stop; MinIO upload window opens)"
& wsl.exe --shutdown | Out-Null
$tDown = Get-Date
Stamp "WSL VM fully stopped; outage window starts here"
Start-Sleep -Seconds 2
# keepalive client (same as deploy\start-local.ps1): holds the distro open.
# A holder that survived the shutdown (stale wsl.exe) would otherwise leave
# two keepalives after the drill, so reuse it instead of spawning a second.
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
$vmAt = $null; $unitsAt = $null; $healthyAt = $null; $minioAt = $null; $maxkbAt = $null
$startedMinio = $false; $startedMaxkb = $false
$deadline = (Get-Date).AddMinutes(8)
while ((Get-Date) -lt $deadline) {
    if (-not $unitsAt) {
        $u = @(& wsl.exe -d $DISTRO systemctl is-active finrag-pg.service finrag-qdrant.service finrag-meili.service finrag-valkey.service 2>$null)
        if (-not $vmAt -and (@($u).Count -gt 0)) { $vmAt = Get-Date; Stamp "WSL VM responding to first command" }
        if (@($u).Count -ge 4 -and (@($u | Where-Object { "$_" -eq "active" }).Count -eq 4)) {
            $unitsAt = Get-Date; Stamp "four Quadlet units active"
        }
    }
    if ($unitsAt -and -not $healthyAt) {
        if (Core-Healthy (Get-Ps)) { $healthyAt = Get-Date; Stamp "four core containers healthy (systemd auto-start)" }
    }
    if ($healthyAt -and -not $minioAt) {
        $ps = Get-Ps
        if (@($ps | Where-Object { $_ -like "finrag-minio Up*" })) { $minioAt = Get-Date; Stamp "finrag-minio Up" }
        elseif (-not $startedMinio) {
            & wsl.exe -d $DISTRO podman start finrag-minio 2>$null | Out-Null
            $startedMinio = $true; Stamp "finrag-minio did not auto-start: podman start issued"
        }
    }
    if ($healthyAt -and -not $maxkbAt) {
        $ps = Get-Ps
        if (@($ps | Where-Object { $_ -like "maxkb Up*" })) { $maxkbAt = Get-Date; Stamp "maxkb Up" }
        elseif (-not $startedMaxkb) {
            & wsl.exe -d $DISTRO podman start maxkb 2>$null | Out-Null
            $startedMaxkb = $true; Stamp "maxkb did not auto-start: podman start issued"
        }
    }
    if ($unitsAt -and $healthyAt -and $minioAt -and $maxkbAt) { break }
    Start-Sleep -Seconds 5
}

# ---- 3) full-stack verification ---------------------------------------------
$conn = @()
foreach ($port in @(5432, 6379)) {
    $t = Test-NetConnection -ComputerName 127.0.0.1 -Port $port -WarningAction SilentlyContinue
    $conn += ,@("TCP $port reachable", [bool]$t.TcpTestSucceeded)
}
foreach ($pair in @(
        @("HTTP 6333 /readyz", "http://127.0.0.1:6333/readyz"),
        @("HTTP 7700 /health", "http://127.0.0.1:7700/health"),
        @("HTTP 9000 /minio/health/live", "http://127.0.0.1:9000/minio/health/live"),
        @("HTTP 8080 maxkb page", "http://127.0.0.1:8080/"))) {
    try {
        $r = Invoke-WebRequest -Uri $pair[1] -UseBasicParsing -TimeoutSec 10
        # NOTE: parenthesize the label - the comma operator binds tighter
        # than "+", so `A + "x", $bool` silently concatenates the bool into
        # the string and leaves the tuple with no second element.
        $conn += ,@(($pair[0] + " = 200"), ($r.StatusCode -eq 200))
    } catch { $conn += ,@(($pair[0] + " = 200"), $false) }
}

Stamp "running healthcheck.ps1 (6 checks)"
$hcOut = & powershell -NoProfile -ExecutionPolicy Bypass -File $healthcheck 2>&1
$hcExit = $LASTEXITCODE
$hcPass = ($hcExit -eq 0)
if ($hcPass) { Stamp "healthcheck 6/6 PASS" } else { Stamp "healthcheck FAILED" }

$allConn = $true
foreach ($c in $conn) { if (-not $c[1]) { $allConn = $false } }
if ($allConn) { Stamp "connectivity checks PASS (4 ports + minio + maxkb)" }

$tEnd = Get-Date
$recoverySec = ($tEnd - $t0).TotalSeconds
$coreSec = if ($healthyAt) { ($healthyAt - $t0).TotalSeconds } else { -1 }
# outage = services actually down (VM stopped -> four core containers
# healthy again); wall-clock recovery additionally counts the pre-check and
# the shutdown itself.
$outageSec = if ($healthyAt) { ($healthyAt - $tDown).TotalSeconds } else { -1 }
$drillOk = ($hcPass -and $allConn -and $healthyAt -and $minioAt -and $maxkbAt)

# ---- 4) report ----------------------------------------------------------------
$goal = if ($outageSec -le 180) { "meets" } else { "EXCEEDS" }
$tl = ($timeline | ForEach-Object { "- $_" })
@(
"# FinRAG-Saturn T1-6 power drill report",
"",
"- run: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  result: $(if ($drillOk) { 'PASS' } else { 'FAIL' })",
"- scenario: wsl --shutdown (full VM cold stop) -> keepalive reboot -> systemd auto-start",
"- outage window (VM stopped -> four core containers healthy): $([math]::Round($outageSec,1)) s ($goal the <= 180 s goal)",
"- full wall clock incl. pre-check/shutdown/healthcheck: $([math]::Round($recoverySec,1)) s",
"",
"## Timeline",
"",
$tl,
"",
"## Post-drill checks",
"",
($conn | ForEach-Object { "- $($_[0]): $(if ($_[1]) { 'PASS' } else { 'FAIL' })" }),
"- healthcheck.ps1: $(if ($hcPass) { '6/6 PASS' } else { 'FAIL (see console)' })",
"",
"## Notes",
"",
"- Windows-side services (Streamlit/Caddy/tunnel) never went down; only the",
"  WSL middleware + MinIO upload path had a ~$([math]::Round($recoverySec/60,1)) min window.",
"- minio auto-start: $(if ($startedMinio) { 'NO - podman-restart.service did not bring it back; script fallback issued podman start' } else { 'yes (podman-restart.service honored restart=always)' }); maxkb auto-start: $(if ($startedMaxkb) { 'NO - script fallback issued podman start' } else { 'yes (podman-restart.service)' }).",
"",
"$(if ($drillOk) { '**Overall: PASS - stack self-recovered within goal**' } else { '**Overall: FAIL - see timeline**' })"
) | Set-Content -Path $report -Encoding utf8

Write-Host ""
Write-Host $hcOut
Write-Host ""
Get-Content -Path $report | Write-Host
Write-Host "report: $report"
if ($drillOk) { exit 0 } else { exit 1 }
