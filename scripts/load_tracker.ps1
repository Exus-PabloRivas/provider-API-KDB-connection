# Load Tracker_precios.xlsx into the KDB market schema.
# 1) dry run (writes nothing)  2) asks  3) real load only if you type the confirmation word
#
#   .\scripts\load_tracker.ps1 -Target sandbox -Database sandbox_prm_s1 -Xlsx C:\path\Tracker_precios.xlsx
#   .\scripts\load_tracker.ps1 -Target dev  -Xlsx C:\path\Tracker_precios.xlsx
#   .\scripts\load_tracker.ps1 -Target prod -Xlsx C:\path\Tracker_precios.xlsx
#
# Needs: az login, and the repo venv (.venv) with the package installed.

param(
    [Parameter(Mandatory)] [ValidateSet("sandbox", "dev", "prod")] [string] $Target,
    [Parameter(Mandatory)] [string] $Xlsx,
    [string] $Database,
    [string] $User = (az account show --query user.name -o tsv)
)

# Not "Stop": Windows PowerShell 5.1 turns a native command's stderr (2>&1) into
# terminating errors. Failures are checked explicitly with $LASTEXITCODE below.
$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo ".venv\Scripts\python.exe"
$logDir = Join-Path $repo "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

switch ($Target) {
    "sandbox" {
        if (-not $Database -or -not $Database.StartsWith("sandbox_")) { throw "-Database sandbox_<initials>_sN is required for -Target sandbox" }
        $env:PGHOST = "psql-knowledge-db-dev.postgres.database.azure.com"; $env:PGDATABASE = $Database
    }
    "dev"  { $env:PGHOST = "psql-knowledge-db-dev.postgres.database.azure.com";  $env:PGDATABASE = "kdb" }
    "prod" { $env:PGHOST = "psql-knowledge-db-prod.postgres.database.azure.com"; $env:PGDATABASE = "kdb" }
}
$env:PGPORT = "5432"; $env:PGUSER = $User; $env:PGSSLMODE = "require"
$env:PGAPPNAME = "provider-kdb:load-tracker:$User"
$env:PYTHONIOENCODING = "utf-8"   # the summary prints "≤"; cp1252 consoles would fail
$env:PGPASSWORD = az account get-access-token --resource-type oss-rdbms --query accessToken -o tsv
if (-not $env:PGPASSWORD) { throw "Could not get an Azure token. Run 'az login' and try again." }

if ($Target -eq "prod") {
    Write-Host "##############################################################" -ForegroundColor Red
    Write-Host "#                     WARNING: PRODUCTION                    #" -ForegroundColor Red
    Write-Host "##############################################################" -ForegroundColor Red
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dryLog = Join-Path $logDir "dryrun_${Target}_$stamp.log"
Write-Host "`n===== 1/2 DRY RUN on $Target ($env:PGDATABASE) - writes nothing =====" -ForegroundColor Cyan
& $python -m provider_kdb.cli load-tracker $Xlsx --target $Target 2>&1 | Tee-Object -FilePath $dryLog
if ($LASTEXITCODE -ne 0) { Write-Host "Dry run FAILED. Nothing was loaded. Log: $dryLog" -ForegroundColor Red; exit 1 }

$word = if ($Target -eq "prod") { "PRODUCCION" } else { "SI" }
$ok = Read-Host "Type $word to load for real on $Target (anything else cancels)"
if ($ok -cne $word) { Write-Host "Cancelled. Nothing was loaded."; exit 0 }

$loadLog = Join-Path $logDir "load_${Target}_$stamp.log"
Write-Host "`n===== 2/2 REAL LOAD on $Target ($env:PGDATABASE) =====" -ForegroundColor Cyan
& $python -m provider_kdb.cli load-tracker $Xlsx --target $Target --confirm 2>&1 | Tee-Object -FilePath $loadLog
if ($LASTEXITCODE -ne 0) { Write-Host "Load FAILED. Log: $loadLog" -ForegroundColor Red; exit 1 }
Write-Host "Load finished. Log: $loadLog"
Write-Host "Reminder: run ANALYZE on market.* afterwards (V529; the loader does not do it yet)."
