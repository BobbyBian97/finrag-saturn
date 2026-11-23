# FinRAG-Saturn connectivity smoke: one-shot PASS/FAIL table across the
# containerized stack - WSL healthcheck.sh (17 units/containers + local HTTP),
# Windows->container published ports, Ollama, the two Caddy edges through
# localhost forwarding, the reverse SSH tunnel unit, the public https entry,
# and MinIO (checked inside the container; it publishes no host port).
# Read-only: never starts/stops anything. Exit code 0 only when ALL PASS.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\t1-smoke.ps1
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "_paths.ps1")

function Test-Http([string]$Name, [string]$Uri, [int]$TimeoutSec = 10) {
    try {
        $r = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec $TimeoutSec
        return @($Name, ($r.StatusCode -eq 200))
    } catch { return @($Name, $false) }
}

function Test-Wsl([string]$Name, [string[]]$WslArgs) {
    & wsl.exe -d $DISTRO -u root -- @WslArgs 2>$null | Out-Null
    return @($Name, ($LASTEXITCODE -eq 0))
}

$rows = @()

# ---- 1) WSL stack healthcheck ---------------------------------------------
$wslRepo = ConvertTo-WslPath $root
$hcOut = & wsl.exe -d $DISTRO -u root -- bash -lc "cd '$wslRepo' && bash deploy/healthcheck.sh" 2>&1
$hcOk = ($LASTEXITCODE -eq 0)
$rows += ,@("[wsl] deploy/healthcheck.sh (17 units)", $hcOk)
if (-not $hcOk) { Write-Host ($hcOut -join "`n") }

# ---- 2) Windows -> published ports ----------------------------------------
foreach ($port in @(5432, 6379)) {
    $t = Test-NetConnection -ComputerName 127.0.0.1 -Port $port -WarningAction SilentlyContinue
    $rows += ,@("[win->wsl] TCP $port (PG/Valkey)", [bool]$t.TcpTestSucceeded)
}
$rows += ,(Test-Http "[win->wsl] HTTP 6333 /readyz (Qdrant)" "http://127.0.0.1:6333/readyz")
$rows += ,(Test-Http "[win->wsl] HTTP 7700 /health (Meili)" "http://127.0.0.1:7700/health")
$rows += ,(Test-Http "[win->wsl] API 8010 /healthz" "http://127.0.0.1:8010/healthz")

# ---- 3) Ollama (Windows native) -------------------------------------------
$ollamaOk = $false
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/ps" -Method Get -TimeoutSec 5 | Out-Null
    $ollamaOk = $true
} catch { $ollamaOk = $false }
$rows += ,@("[ollama] 11434 /api/ps", $ollamaOk)

# ---- 4) portproxy (SYSTEM network task) -----------------------------------
$wslIps = (& wsl.exe -d $DISTRO -u root -- hostname -I 2>$null) -split '\s+'
$wslIp = @($wslIps | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' }) | Select-Object -First 1
$proxy = @(& netsh.exe interface portproxy show v4tov4 2>$null)
$p8089 = @($proxy | Where-Object { $_ -match '^0\.0\.0\.0\s+8089\s+' }) | Select-Object -First 1
$p11434 = @($proxy | Where-Object { $_ -match '\s11434\s+127\.0\.0\.1\s+11434\s*$' }) | Select-Object -First 1
$rows += ,@("[net] portproxy 8089 -> $wslIp", [bool]($p8089 -and $wslIp -and ($p8089 -match [regex]::Escape($wslIp))))
$rows += ,@("[net] portproxy 11434 -> 127.0.0.1", [bool]$p11434)

# ---- 5) Caddy edges ---------------------------------------------------------
$rows += ,(Test-Http "[caddy] 8088 /_stcore/health" "http://127.0.0.1:8088/_stcore/health")
$rows += ,(Test-Http "[caddy] 8089 admin page" "http://127.0.0.1:8089/")

# ---- 6) reverse tunnel (container unit) -----------------------------------
& wsl.exe -d $DISTRO -u root -- systemctl is-active finrag-tunnel.service 2>$null | Out-Null
$rows += ,@("[tunnel] finrag-tunnel.service active", ($LASTEXITCODE -eq 0))

# ---- 7) MinIO (container-internal; no published port) ---------------------
$rows += ,(Test-Wsl "[minio] container /minio/health/live" @("podman", "exec", "finrag-minio", "curl", "-sf", "http://127.0.0.1:9000/minio/health/live"))

# ---- 8) public entry --------------------------------------------------------
$rows += ,(Test-Http "[public] https://finrag.ai-bong.cn/ 200" "https://finrag.ai-bong.cn/" 20)

# ---- report ------------------------------------------------------------------
$failed = 0
Write-Host ("{0,-52} {1}" -f "CHECK", "STATUS")
Write-Host ("{0,-52} {1}" -f ("-" * 52), ("-" * 6))
foreach ($r in $rows) {
    $status = "PASS"
    if (-not $r[1]) { $status = "FAIL"; $failed++ }
    Write-Host ("{0,-52} {1}" -f $r[0], $status)
}
Write-Host ""
Write-Host ("{0}/{1} checks passed" -f ($rows.Count - $failed), $rows.Count)
if ($failed -gt 0) { Write-Host "SMOKE: FAIL"; exit 1 }
Write-Host "SMOKE: ALL PASS"
exit 0
