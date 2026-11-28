# FinRAG-Saturn T1-4 restore drill (Windows orchestrator).
# Decrypts the LATEST encrypted PG backup in the staging dir, proves the
# plaintext hash still matches the backup manifest, then runs a full
# PG restore drill inside finrag-pg via deploy/backup/restore-drill-pg.sh
# (WSL): scratch db finrag_drill gets canary data, is dumped/dropped/
# restored/verified row-by-row; the production backup artifact is restored
# as well; the scratch db is always cleaned up. Qdrant/Meili empty-state
# (pre-T2) is recorded as a note. Writes <local>\data\experiments\t1\
# restore-drill-<ts>.md and exits 0 only on PASS.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\restore-drill.ps1
# Params:
#   -Staging   staging dir (default <local>\backups\t1\staging)
#   -LocalRoot finrag-saturn-local root (default: FINRAG_LOCAL_DIR / sibling)
param(
    [string]$Staging = "",
    [string]$LocalRoot = ""
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $root "deploy\_paths.ps1")
if (-not $LocalRoot) { $LocalRoot = Get-FinragLocalRoot -RepoRoot $root }
if (-not $Staging) { $Staging = Join-Path $LocalRoot "backups\t1\staging" }

$ageExe   = Join-Path $LocalRoot "tools\age\age.exe"
$keyFile  = Join-Path $LocalRoot "secrets\backup\age\age.key"
# Resolve the WSL helper next to THIS script: works from the live repo and
# from any worktree checkout (the old hardcoded .wt\integration path broke
# DR as soon as that worktree was removed).
$helper   = Join-Path $PSScriptRoot "restore-drill-pg.sh"
$drillDir = Join-Path $LocalRoot "data\tmp\restore-drill"
$reports  = Join-Path $LocalRoot "data\experiments\t1"
$TS = Get-Date -Format "yyyyMMdd-HHmmss"

foreach ($p in @($ageExe, $keyFile, $helper)) {
    if (-not (Test-Path $p)) { Write-Error "missing: $p"; exit 1 }
}

# ---- pick the latest encrypted PG backup --------------------------------
$pgAge = Get-ChildItem -Path $Staging -Filter "pg-*.dump.age" -File |
    Sort-Object Name | Select-Object -Last 1
if (-not $pgAge) { Write-Error "no pg-*.dump.age in $Staging (run encrypt-backups.ps1 first)"; exit 1 }
$pgPlainName = $pgAge.Name -replace '\.age$', ''

# ---- find its manifest entry (expected plaintext sha256) -----------------
$manifest = Get-ChildItem -Path $Staging -Filter "manifest-*.txt" -File |
    Sort-Object Name | Select-Object -Last 1
$manifestSha = ""
if ($manifest) {
    $hit = Select-String -Path $manifest.FullName -Pattern ("^" + [regex]::Escape($pgPlainName) + "\t([0-9a-f]{64})\t") |
        Select-Object -First 1
    if ($hit) { $manifestSha = $hit.Matches[0].Groups[1].Value }
}

# ---- decrypt to the drill temp dir --------------------------------------
New-Item -ItemType Directory -Force -Path $drillDir, $reports | Out-Null
$decDump = Join-Path $drillDir "pg-latest.dump"
& $ageExe -d -i $keyFile -o $decDump $pgAge.FullName
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $decDump)) {
    Write-Error "age decrypt failed for $($pgAge.Name)"; exit 1
}
$decSha = (Get-FileHash -Path $decDump -Algorithm SHA256).Hash.ToLower()
$decryptOk = ($manifestSha -and ($decSha -eq $manifestSha))

# ---- run the PG drill inside WSL -----------------------------------------
# Windows path -> WSL /mnt/<drive>/... on any drive letter (not just D:).
function ConvertTo-WslPath([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full -match '^([A-Za-z]):[\\/](.*)$') {
        return "/mnt/$($Matches[1].ToLower())/$($Matches[2] -replace '\\', '/')"
    }
    return ($full -replace '\\', '/')
}
$wslDrillDir = ConvertTo-WslPath $drillDir
$wslDump = ConvertTo-WslPath $decDump
$wslHelper = ConvertTo-WslPath $helper
# Windows PowerShell 5.1 promotes native stderr to terminating errors when
# $ErrorActionPreference is Stop; the helper intentionally prints psql
# notices/errors, so relax it around this call only.
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$out = & wsl.exe -d Ubuntu-22.04 bash $wslHelper $wslDrillDir $wslDump 2>&1
$ErrorActionPreference = $prevEap
$kvp = @{}
foreach ($line in @($out)) {
    if ("$line" -match '^([A-Z_]+)=(.*)$') { $kvp[$Matches[1]] = $Matches[2] }
}
Write-Host ($out -join "`n")

# ---- meili/qdrant empty-state notes --------------------------------------
# markers may exist as plaintext (pre-encrypt) or as .age (post-encrypt)
$meiliEmpty = ((@(Get-ChildItem -Path $Staging -Filter "meili-empty-*.txt" -ErrorAction SilentlyContinue).Count -gt 0) -or
               (@(Get-ChildItem -Path $Staging -Filter "meili-empty-*.txt.age" -ErrorAction SilentlyContinue).Count -gt 0))
$qdrantEmpty = ((@(Get-ChildItem -Path $Staging -Filter "qdrant-empty-*.txt" -ErrorAction SilentlyContinue).Count -gt 0) -or
                (@(Get-ChildItem -Path $Staging -Filter "qdrant-empty-*.txt.age" -ErrorAction SilentlyContinue).Count -gt 0))

# ---- verdict -------------------------------------------------------------
$pass = ($decryptOk) -and
    ($kvp["CANARY_PASS"] -eq "true") -and
    ($kvp["BACKUP_PASS"] -eq "true") -and
    ($kvp["CLEANUP_PASS"] -eq "true") -and
    ($kvp["SCRATCH_LEFT"] -eq "0")

# ---- report --------------------------------------------------------------
$report = Join-Path $reports ("restore-drill-$TS.md")
$tableCount = if ($kvp.ContainsKey("BACKUP_TABLES")) { $kvp["BACKUP_TABLES"] } else { "?" }
@(
"# FinRAG-Saturn T1-4 restore drill report",
"",
"- run: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  result: $(if ($pass) { 'PASS' } else { 'FAIL' })",
"- input: $($pgAge.Name) ($([math]::Round($pgAge.Length/1KB,1)) KB, encrypted)",
"- decrypt sha256: $decSha",
"- manifest sha256: $manifestSha  -> $(if ($decryptOk) { 'MATCH' } else { 'MISMATCH' })",
"",
"## PG canary round-trip (scratch db finrag_drill)",
"",
"- canary rows created: $($kvp['CANARY_CREATED'])",
"- scratch dump: $($kvp['CANARY_DUMP_BYTES']) bytes (custom format, deleted after drill)",
"- after drop + restore: count=$($kvp['CANARY_COUNT'])",
"- tags: $($kvp['CANARY_TAGS'])",
"- canary verdict: $($kvp['CANARY_PASS'])",
"",
"## PG production backup restore (same scratch db)",
"",
"- pg_restore exit code: $($kvp['BACKUP_RESTORE_RC'])",
"- user tables in restored db: $tableCount",
"- TABLE DATA entries in dump: $($kvp['BACKUP_TABLE_DATA_ENTRIES']) (must be >=4; schema-only/truncated dumps are rejected)",
"- backup restore verdict: $($kvp['BACKUP_PASS'])",
"",
"## Qdrant / Meilisearch",
"",
$(if ($qdrantEmpty) { "- Qdrant: backup run recorded an EMPTY state (0 collections, pre-T2); real snapshot restore drill lands with T2 data." } else { "- Qdrant: real snapshots exist; restore drill to be extended in T2." }),
$(if ($meiliEmpty) { "- Meili: backup run recorded an EMPTY state (0 indexes, pre-T2); real dump import drill lands with T2 data." } else { "- Meili: real dump exists; restore drill to be extended in T2." }),
"",
"## Cleanup",
"",
"- scratch db finrag_drill dropped: $($kvp['CLEANUP_PASS']) (databases remaining: $($kvp['SCRATCH_LEFT']))",
"- decrypted temp dir removed at end of run",
"",
"$(if ($pass) { '**Overall: PASS**' } else { '**Overall: FAIL**' })"
) | Set-Content -Path $report -Encoding utf8

# decrypted plaintext must not linger: the drill script deleted the canary
# dump; remove the decrypted production dump too (evidence lives in .age).
Remove-Item -Force $decDump -ErrorAction SilentlyContinue
Remove-Item -Force (Join-Path $drillDir "canary.dump") -ErrorAction SilentlyContinue
if (-not (Get-ChildItem $drillDir -ErrorAction SilentlyContinue)) {
    Remove-Item -Force $drillDir -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "restore drill: $(if ($pass) { 'PASS' } else { 'FAIL' })  report: $report"
if ($pass) { exit 0 } else { exit 1 }
