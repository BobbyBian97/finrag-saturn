# FinRAG Saturn healthcheck (T0-6/T1): read-only availability probe.
# Checks the API /healthz endpoint, the Streamlit listeners, the tunnel ssh
# (any local target port) and the two Caddy edges; prints a PASS/FAIL table
# and exits 0 only when everything passes. Never starts, stops or restarts
# anything.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\healthcheck.ps1
$ErrorActionPreference = "Continue"

$apiOk = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8010/healthz" -UseBasicParsing -TimeoutSec 5
    $apiOk = ($resp.StatusCode -eq 200)
} catch {
    $apiOk = $false
}

$qaOk = [bool](Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue)
$adminOk = [bool](Get-NetTCPConnection -LocalPort 8502 -State Listen -ErrorAction SilentlyContinue)

# Any live reverse forward owning the server-side 8501 slot, whatever its
# local target port (8501 legacy direct / 8088 via the Caddy edge).
$tunnelOk = [bool](
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
        Where-Object { $_.CommandLine -match "-R\s+127\.0\.0\.1:8501:127\.0\.0\.1:\d+" }
)

# T1: Caddy public edge - Streamlit health through the proxy (expects 200).
$publicEdgeOk = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8088/_stcore/health" -UseBasicParsing -TimeoutSec 5
    $publicEdgeOk = ($resp.StatusCode -eq 200)
} catch {
    $publicEdgeOk = $false
}

# T1: Caddy admin edge - admin page through the proxy (expects 200).
$adminEdgeOk = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8089/" -UseBasicParsing -TimeoutSec 5
    $adminEdgeOk = ($resp.StatusCode -eq 200)
} catch {
    $adminEdgeOk = $false
}

$rows = @(
    @{ Check = "API /healthz (127.0.0.1:8010)";           Ok = $apiOk },
    @{ Check = "QA Streamlit listen (8501)";              Ok = $qaOk },
    @{ Check = "Admin Streamlit listen (8502)";           Ok = $adminOk },
    @{ Check = "Reverse tunnel ssh (-R 8501 any target)"; Ok = $tunnelOk },
    @{ Check = "Caddy public edge (8088 /_stcore/health)"; Ok = $publicEdgeOk },
    @{ Check = "Caddy admin edge (8089 page)";            Ok = $adminEdgeOk }
)

$failed = 0
Write-Host ("{0,-42} {1}" -f "CHECK", "STATUS")
Write-Host ("{0,-42} {1}" -f ("-" * 42), "-" * 6)
foreach ($row in $rows) {
    $status = "PASS"
    if (-not $row.Ok) { $status = "FAIL"; $failed++ }
    Write-Host ("{0,-42} {1}" -f $row.Check, $status)
}

if ($failed -gt 0) {
    Write-Host "$failed check(s) FAILED"
    exit 1
}
Write-Host "all checks passed"
exit 0
