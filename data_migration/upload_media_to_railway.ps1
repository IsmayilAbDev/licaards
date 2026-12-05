param(
    [Parameter(Mandatory = $true)]
    [string]$Volume,
    [string]$LocalMedia = "media",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$MediaPath = Join-Path $Root $LocalMedia

if (-not (Test-Path $MediaPath)) {
    throw "Media directory not found: $MediaPath"
}
if (-not (Get-Command railway -ErrorAction SilentlyContinue)) {
    throw "Railway CLI is not installed or not on PATH."
}

# Link the project/service first:
#   railway link
#
# The volume must be mounted at /app/media (or set DJANGO_MEDIA_ROOT to the
# mount path). This uploads the CONTENTS of media/ into the volume root, so
# media/cards/... becomes /app/media/cards/...
Get-ChildItem $MediaPath -Force | ForEach-Object {
    $RemotePath = "/" + $_.Name
    $Arguments = @(
        "volume", "files",
        "--volume", $Volume,
        "upload", $_.FullName, $RemotePath,
        "--overwrite",
        "--concurrency", "8"
    )
    if ($DryRun) {
        Write-Host ("railway " + ($Arguments -join " "))
    } else {
        & railway @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Media upload failed for $($_.FullName)"
        }
    }
}

Write-Host "Media upload completed (or printed with -DryRun)."
