# FinRAG-Saturn shared path helpers (dot-source from deploy\*.ps1).
#
# Runtime files (config/secrets/data/logs/backups) live OUTSIDE the repo in
# the sibling folder finrag-saturn-local (or $env:FINRAG_LOCAL_DIR). When
# that folder is absent (CI / fresh clone) the repo root is used as fallback.
#
#   $root = Split-Path -Parent $PSScriptRoot
#   . (Join-Path $PSScriptRoot "_paths.ps1")
#   $local = Get-FinragLocalRoot -RepoRoot $root
#
# Keep this file ASCII-only (Windows PowerShell 5.1 parses BOM-less scripts
# as ANSI/GBK on this host).

function Get-FinragLocalRoot {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $override = $env:FINRAG_LOCAL_DIR
    if ($override -and (Test-Path $override)) {
        return (Resolve-Path $override).Path
    }
    $sibling = Join-Path (Split-Path -Parent $RepoRoot) "finrag-saturn-local"
    if (Test-Path $sibling) {
        return (Resolve-Path $sibling).Path
    }
    return $RepoRoot
}

# Resolve the env file: <local>\config\.env first, then <repo>\.env.
function Get-FinragEnvFile {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [Parameter(Mandatory = $true)][string]$LocalRoot
    )
    $localEnv = Join-Path $LocalRoot "config\.env"
    if (Test-Path $localEnv) { return $localEnv }
    $repoEnv = Join-Path $RepoRoot ".env"
    if (Test-Path $repoEnv) { return $repoEnv }
    return $null
}

# Windows path -> WSL mount path on any drive letter (D:\a\b -> /mnt/d/a/b).
function ConvertTo-WslPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full -match '^([A-Za-z]):[\\/](.*)$') {
        return "/mnt/$($Matches[1].ToLower())/$($Matches[2] -replace '\\', '/')"
    }
    return ($full -replace '\\', '/')
}
