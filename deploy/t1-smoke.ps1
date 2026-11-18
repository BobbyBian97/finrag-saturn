# FinRAG-Saturn T1-6 connectivity smoke: one-shot PASS/FAIL table across
# the whole T1 surface - four Quadlet containers healthy + units active,
# Windows->container port reachability (PG/Valkey TCP, Qdrant/Meili HTTP),
# Caddy edges, reverse tunnel ssh, the public https entry, and MinIO.
# Read-only: never starts/stops anything. Exit code 0 only when ALL PASS.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\t1-smoke.ps1
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"

function Test-Http([string]$Name, [string]$Uri, [int]$TimeoutSec = 10) {
    try {
        $r = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec $TimeoutSec
        return @($Name, ($r.StatusCode -eq 200))
    } catch { return @($Name, $false) }
}

$rows = @()

# ---- 1) four middleware containers healthy (inside WSL) ------------------
# NOTE: no "|" in the --format string - wsl.exe hands the joined command line
# to the WSL default shell, which would read an unquoted pipe as a pipeline.
$podmanPs = (& wsl.exe -d $DISTRO podman ps --format "{{.Names}} {{.Status}}" 2>$null)
if (-not $podmanPs) { $podmanPs = @() }
foreach ($c in @("finrag-pg", "finrag-qdrant", "finrag-meili", "finrag-valkey")) {
    $line = @($podmanPs | Where-Object { $_ -like "$c *" }) | Select-Object -First 1
    $ok = ($line -match "Up .*\(healthy\)")
    $rows += ,@("[wsl podman] $c Up (healthy)", [bool]$ok)
}

# ---- 2) four systemd units active ------------------------------------------
$unitOut = (& wsl.exe -d $DISTRO systemctl is-active finrag-pg.service finrag-qdrant.service finrag-meili.service finrag-valkey.service 2>$null)
$units = @("finrag-pg", "finrag-qdrant", "finrag-meili", "finrag-valkey")
for ($i = 0; $i -lt 4; $i++) {
    $ok = (@($unitOut)[$i] -eq "active")
    $rows += ,@("[systemd] $($units[$i]).service active", [bool]$ok)
}

# ---- 3) Windows -> container connectivity ----------------------------------
foreach ($port in @(5432, 6379)) {
    $t = Test-NetConnection -ComputerName 127.0.0.1 -Port $port -WarningAction SilentlyContinue
    $rows += ,@("[win->wsl] TCP $port (PG/Valkey)", [bool]$t.TcpTestSucceeded)
}
$rows += ,(Test-Http "[win->wsl] HTTP 6333 /readyz (Qdrant)" "http://127.0.0.1:6333/readyz")
$rows += ,(Test-Http "[win->wsl] HTTP 7700 /health (Meili)" "http://127.0.0.1:7700/health")

# ---- 4) Caddy edges ---------------------------------------------------------
$rows += ,(Test-Http "[caddy] 8088 /_stcore/health" "http://127.0.0.1:8088/_stcore/health")
$rows += ,(Test-Http "[caddy] 8089 admin page" "http://127.0.0.1:8089/")

# ---- 5) reverse tunnel ssh ---------------------------------------------------
$tunnelOk = [bool](
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
        Where-Object { $_.CommandLine -match "-R\s+127\.0\.0\.1:8501:127\.0\.0\.1:\d+" }
)
$rows += ,@("[tunnel] ssh -R 8501 alive", $tunnelOk)

# ---- 6) public entry ---------------------------------------------------------
$rows += ,(Test-Http "[public] https://finrag.ai-bong.cn/ 200" "https://finrag.ai-bong.cn/" 20)

# ---- 7) MinIO ----------------------------------------------------------------
$rows += ,(Test-Http "[minio] 9000 /minio/health/live" "http://127.0.0.1:9000/minio/health/live")

# ---- report ------------------------------------------------------------------
$failed = 0
Write-Host ("{0,-46} {1}" -f "CHECK", "STATUS")
Write-Host ("{0,-46} {1}" -f ("-" * 46), ("-" * 6))
foreach ($r in $rows) {
    $status = "PASS"
    if (-not $r[1]) { $status = "FAIL"; $failed++ }
    Write-Host ("{0,-46} {1}" -f $r[0], $status)
}
Write-Host ""
Write-Host ("{0}/{1} checks passed" -f ($rows.Count - $failed), $rows.Count)
if ($failed -gt 0) { Write-Host "T1 SMOKE: FAIL"; exit 1 }
Write-Host "T1 SMOKE: ALL PASS"
exit 0
