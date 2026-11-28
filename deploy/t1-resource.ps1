# FinRAG-Saturn T1-6 resource gate measurement.
# Snapshot `podman stats --no-stream` for the four CORE middleware
# containers (finrag-pg/-qdrant/-meili/-valkey), sum their memory and
# compare against the T1 gate (core <= 1.0 GB; the <= 1.6 GB budget that
# also counts monitoring is a T3 concern and is NOT measured here).
# all other containers are printed as non-gate reference only. Also reports
# the WSL ext4.vhdx path + size (must live off the Windows system drive).
# Writes a Markdown report to <finrag-saturn-local>\data\experiments\t1\
# resource-<ts>.md and prints it; exit 0 only when the gate holds and the
# vhdx is not on the system drive.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\t1-resource.ps1
param([string]$WslVhdx = $env:FINRAG_WSL_VHDX)
$ErrorActionPreference = "Continue"
$env:WSL_UTF8 = "1"
$DISTRO = "Ubuntu-22.04"
$TS = Get-Date -Format "yyyyMMdd-HHmmss"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "_paths.ps1")
$local = Get-FinragLocalRoot -RepoRoot $root
$report = Join-Path $local "data\experiments\t1\resource-$TS.md"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $report) | Out-Null

# ---- collect podman stats ---------------------------------------------------
# NOTE: no "|" in --format (wsl.exe re-parses the joined line in WSL's shell).
$stats = (& wsl.exe -d $DISTRO -u root -- podman stats --no-stream --format "{{.Name}} {{.MemUsage}}" 2>$null)
if (-not $stats) { Write-Error "podman stats returned nothing (WSL down?)"; exit 1 }

function Convert-Mem([string]$text) {
    # "4.48MB" / "1.2kB" / "990B" -> bytes; podman labels are decimal-ish but
    # we interpret them as binary units (slightly conservative for the gate,
    # and the gate has an order of magnitude of headroom anyway).
    if ($text -match '^([\d.]+)\s*([kMG]?B)') {
        $v = [double]$Matches[1]
        switch ($Matches[2]) {
            "B"  { return [long]$v }
            "kB" { return [long]($v * 1KB) }
            "MB" { return [long]($v * 1MB) }
            "GB" { return [long]($v * 1GB) }
        }
    }
    return -1
}

$core = @("finrag-pg", "finrag-qdrant", "finrag-meili", "finrag-valkey")
$coreSum = 0L
$lines = @()
foreach ($s in @($stats)) {
    $parts = "$s" -split '\s+', 2
    if ($parts.Count -lt 2) { continue }
    $name = $parts[0]
    $used = ($parts[1] -split '\s+/')[0].Trim()
    $bytes = Convert-Mem $used
    $isCore = ($core -contains $name)
    if ($isCore -and $bytes -gt 0) { $coreSum += $bytes }
    $gateMark = if ($isCore) { "gate" } else { "ref (not in gate)" }
    $lines += [pscustomobject]@{
        Name = $name; Used = $used; Bytes = $bytes; Role = $gateMark
    }
}

# ---- WSL vhdx location/size ---------------------------------------------------
# Prefer -WslVhdx / FINRAG_WSL_VHDX; otherwise resolve the distro's BasePath
# from the Lxss registry (handles Store and custom WSL install locations).
$vhdx = $WslVhdx
if (-not $vhdx) {
    try {
        $distro = Get-ChildItem "HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss" -ErrorAction Stop |
            ForEach-Object { Get-ItemProperty $_.PSPath } |
            Where-Object { $_.DistributionName -eq $DISTRO } |
            Select-Object -First 1
        if ($distro -and $distro.BasePath) {
            $vhdx = Join-Path ($distro.BasePath -replace '^\\\\\?\\', '') "ext4.vhdx"
        }
    } catch {
        $vhdx = $null
    }
}
$vhdxOk = $false
$vhdxSizeGB = 0
$vhdxDisplay = $vhdx
if ($vhdx -and (Test-Path $vhdx)) {
    $vhdxSizeGB = [math]::Round((Get-Item $vhdx).Length / 1GB, 1)
    # Gate: the WSL VM disk must not sit on the Windows system drive.
    $vhdxDrive = (Get-Item $vhdx).PSDrive.Name
    $vhdxOk = [bool]($vhdxDrive -and ($vhdxDrive -ne $env:SystemDrive.TrimEnd(':')))
} elseif ($vhdx) {
    $vhdxDisplay = "(not found: $vhdx)"
} else {
    $vhdxDisplay = "(not configured; pass -WslVhdx or set FINRAG_WSL_VHDX)"
}

# ---- gate verdict ---------------------------------------------------------------
$gateBytes = 1.0GB
$gatePass = ($coreSum -le $gateBytes) -and $vhdxOk

# ---- report ----------------------------------------------------------------------
$coreMb = [math]::Round($coreSum / 1MB, 1)
$table = $lines | ForEach-Object {
    "- $($_.Name): $($_.Used) [$($_.Role)]"
}
@(
"# FinRAG-Saturn T1-6 resource gate report",
"",
"- run: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
"- podman stats --no-stream (memory per container, cgroup accounting):",
"",
$table,
"",
"- core middleware total: $coreMb MB ($($coreSum) bytes)",
"- T1 gate: core <= 1.0 GB -> $(if ($coreSum -le $gateBytes) { 'PASS' } else { 'FAIL' })",
"  (the <= 1.6 GB budget including monitoring is a T3 measurement, out of scope here)",
"- WSL ext4.vhdx: $vhdxDisplay ($vhdxSizeGB GB) -> $(if ($vhdxOk) { 'off system drive' } else { 'CHECK PATH / SYSTEM DRIVE' })",
"",
"$(if ($gatePass) { '**Overall: PASS**' } else { '**Overall: FAIL**' })"
) | Set-Content -Path $report -Encoding utf8

Get-Content -Path $report | Write-Host
Write-Host "report: $report"
if ($gatePass) { exit 0 } else { exit 1 }
