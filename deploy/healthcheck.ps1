# FinRAG Saturn healthcheck (T0-6): read-only availability probe.
# Checks the API /healthz endpoint, Streamlit listeners and the tunnel ssh
# process; prints a PASS/FAIL table and exits 0 only when everything passes.
# Never starts, stops or restarts anything.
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

$tunnelOk = [bool](
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
        Where-Object { $_.CommandLine -like "*-R 127.0.0.1:8501:127.0.0.1:8501*" }
)

$rows = @(
    @{ Check = "API /healthz (127.0.0.1:8010)";  Ok = $apiOk },
    @{ Check = "QA Streamlit listen (8501)";    Ok = $qaOk },
    @{ Check = "Admin Streamlit listen (8502)"; Ok = $adminOk },
    @{ Check = "Reverse tunnel ssh (-R 8501)";  Ok = $tunnelOk }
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
