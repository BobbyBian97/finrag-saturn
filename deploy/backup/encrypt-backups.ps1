# FinRAG-Saturn T1-4: encrypt staged middleware backups with age (X25519).
# For every backup artifact in the staging dir (manifest files stay in
# plaintext per policy), produces <file>.age with the public recipient key,
# verifies the ciphertext exists, then DELETES the plaintext and appends an
# auditable line to <local>\backups\backup-log.csv (time, file, sha256,
# operator). After this script the staging dir holds .age packages +
# manifests only: safe to hand off once the off-machine approval record
# exists (see deploy\backup\README.md).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\backup\encrypt-backups.ps1
# Params:
#   -Staging  staging dir (default <local>\backups\t1\staging)
#   -LocalRoot finrag-saturn-local root (default: FINRAG_LOCAL_DIR, then the
#              sibling folder, then the repo root)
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
$pubFile  = Join-Path $LocalRoot "secrets\backup\age\age.pub"
$keyFile  = Join-Path $LocalRoot "secrets\backup\age\age.key"
$logCsv   = Join-Path $LocalRoot "backups\backup-log.csv"

foreach ($p in @($ageExe, $pubFile)) {
    if (-not (Test-Path $p)) { Write-Error "missing: $p (run the age setup in deploy\backup\README.md first)"; exit 1 }
}
if (-not (Test-Path $Staging)) { Write-Error "staging dir not found: $Staging"; exit 1 }

# Tighten the age private key to the current user only. NTFS/ACL is the real
# permission layer on D: (drvfs ignores Unix modes); idempotent, safe to run
# every time, and prevents the machine default inheritance from leaving the
# only decryption key readable by other local accounts.
if (Test-Path $keyFile) {
    & icacls.exe $keyFile /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Warning "icacls could not tighten $keyFile; check manually (README: 权限收紧)" }
}

# Recipient = the age1... line from age.pub (the file may carry comments).
$recipient = (Get-Content $pubFile | Where-Object { $_ -match '^age1' } | Select-Object -First 1)
if (-not $recipient) { Write-Error "no age1... recipient in $pubFile"; exit 1 }

if (-not (Test-Path $logCsv)) {
    "timestamp,file,sha256,operator" | Set-Content -Path $logCsv -Encoding ascii
}

$encrypted = 0
$failed = 0
Get-ChildItem -Path $Staging -File | Where-Object {
    # Keep manifests in plaintext (only names/hashes/sizes, no secrets);
    # skip anything already encrypted and the ciphertext itself.
    ($_.Name -notmatch '^manifest-.*\.txt$') -and ($_.Name -notmatch '\.age$')
} | ForEach-Object {
    $plain = $_.FullName
    $cipher = "$plain.age"
    if (Test-Path $cipher) {
        Write-Host "SKIP (already encrypted): $($_.Name)"
        return
    }
    $sha = (Get-FileHash -Path $plain -Algorithm SHA256).Hash.ToLower()
    & $ageExe -r $recipient -o $cipher $plain
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $cipher)) {
        Write-Host "FAIL: age could not encrypt $($_.Name)"
        $script:failed++
        return
    }
    Remove-Item -Path $plain -Force
    $line = "{0},{1},{2},{3}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:sszzz"), $_.Name, $sha, "backup-script"
    Add-Content -Path $logCsv -Value $line -Encoding ascii
    Write-Host "OK  $($_.Name) -> $($_.Name).age  plaintext removed"
    $script:encrypted++
}

Write-Host ""
Write-Host "encrypted=$encrypted failed=$failed"
Write-Host "log: $logCsv"
Write-Host "manifest files kept in plaintext: $(@(Get-ChildItem $Staging -Filter 'manifest-*.txt').Count)"
if ($failed -gt 0) { exit 1 }
exit 0
