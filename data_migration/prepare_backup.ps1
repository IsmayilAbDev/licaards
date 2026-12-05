param(
    [string]$Python = "",
    [string]$BackupRoot = "backups"
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not $Python) {
    $Candidate = Join-Path $Root "venv\Scripts\python.exe"
    if (Test-Path $Candidate) {
        $Python = $Candidate
    } else {
        $Python = "python"
    }
}

$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$BackupDir = Join-Path (Join-Path $Root $BackupRoot) $Stamp
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null

Write-Host "Creating SQLite backup..."
& $Python "data_migration\backup_sqlite.py" `
    --source "db.sqlite3" `
    --output (Join-Path $BackupDir "db.sqlite3")
if ($LASTEXITCODE -ne 0) { throw "SQLite backup failed." }

Write-Host "Exporting application data..."
& $Python "data_migration\export_sqlite_data.py" `
    --output (Join-Path $BackupDir "li_core_data.json") `
    --manifest (Join-Path $BackupDir "migration_manifest.json")
if ($LASTEXITCODE -ne 0) { throw "Data export failed." }

Write-Host "Creating media manifest..."
& $Python "data_migration\media_manifest.py" `
    --media-root "media" `
    --output (Join-Path $BackupDir "media_manifest.json")
if ($LASTEXITCODE -ne 0) { throw "Media manifest creation failed." }

$MediaItems = Get-ChildItem (Join-Path $Root "media") -Force -ErrorAction SilentlyContinue
if ($MediaItems) {
    Write-Host "Creating media archive..."
    Compress-Archive -Path (Join-Path $Root "media\*") `
        -DestinationPath (Join-Path $BackupDir "media.zip") `
        -CompressionLevel Optimal
}

$ChecksumPath = Join-Path $BackupDir "checksums.sha256.txt"
Get-ChildItem $BackupDir -File |
    Where-Object { $_.Name -ne "checksums.sha256.txt" } |
    ForEach-Object {
        $Hash = (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLowerInvariant()
        "$Hash  $($_.Name)"
    } | Set-Content -Encoding ASCII $ChecksumPath

Write-Host ""
Write-Host "Backup completed: $BackupDir"
Write-Host "Do not commit this directory to Git; it contains user data."
