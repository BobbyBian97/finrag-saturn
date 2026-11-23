# FinRAG Saturn healthcheck: read-only availability probe.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\healthcheck.ps1
#
# Two layers:
#   1. WSL stack: deploy/healthcheck.sh (17 systemd units / containers + local
#      HTTP probes inside the distro) - exit code propagates.
#   2. Windows host: Ollama 11434, the two edges through localhost forwarding,
#      and the two portproxy entries written by the SYSTEM network task.
# Never starts, stops or restarts anything. Exit 0 only when everything passes.
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "_paths.ps1")

function Test-Http([string]$Uri, [int]$TimeoutSec = 5) {
    try {
        $resp = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

$rows = @()
$failed = 0
function Add-Row([string]$Check, [bool]$Ok) {
    $script:rows += ,@($Check, $Ok)
    if (-not $Ok) { $script:failed++ }
}

Write-Host "== WSL stack (deploy/healthcheck.sh) =="
$wslRepo = ConvertTo-WslPath $root
$wslOut = & wsl.exe -d $DISTRO -u root -- bash -lc "cd '$wslRepo' && bash deploy/healthcheck.sh" 2>&1
$wslExit = $LASTEXITCODE
Write-Host ($wslOut -join "`n")
if ($wslExit -eq 0) { Add-Row "WSL stack healthcheck.sh" $true }
else { Add-Row "WSL stack healthcheck.sh" $false }

Write-Host "== Windows host =="
$ollamaOk = $false
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/ps" -Method Get -TimeoutSec 5 | Out-Null
    $ollamaOk = $true
} catch { $ollamaOk = $false }
Add-Row "Ollama 11434 /api/ps" $ollamaOk

Add-Row "API 8010 /healthz" (Test-Http "http://127.0.0.1:8010/healthz")
Add-Row "Public edge 8088 /_stcore/health" (Test-Http "http://127.0.0.1:8088/_stcore/health")
Add-Row "Admin edge 8089 page" (Test-Http "http://127.0.0.1:8089/")

$wslIps = (& wsl.exe -d $DISTRO -u root -- hostname -I 2>$null) -split '\s+'
$wslIp = @($wslIps | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' }) | Select-Object -First 1
$proxy = @(& netsh.exe interface portproxy show v4tov4 2>$null)
$p8089 = @($proxy | Where-Object { $_ -match '^0\.0\.0\.0\s+8089\s+' }) | Select-Object -First 1
$p11434 = @($proxy | Where-Object { $_ -match '\s11434\s+127\.0\.0\.1\s+11434\s*$' }) | Select-Object -First 1
$proxyOk = [bool]($p8089 -and $p11434 -and $wslIp -and ($p8089 -match [regex]::Escape($wslIp)))
Add-Row "portproxy 8089->$wslIp + 11434" $proxyOk

Write-Host ""
Write-Host ("{0,-42} {1}" -f "CHECK", "STATUS")
Write-Host ("{0,-42} {1}" -f ("-" * 42), "-" * 6)
foreach ($row in $rows) {
    $status = "PASS"
    if (-not $row[1]) { $status = "FAIL" }
    Write-Host ("{0,-42} {1}" -f $row[0], $status)
}

if ($failed -gt 0) {
    Write-Host "$failed check(s) FAILED"
    exit 1
}
Write-Host "all checks passed"
exit 0
