[CmdletBinding()]
param(
    [string]$Notes = "",
    [switch]$Draft
)

$ErrorActionPreference = "Stop"

$Repo = "3u2t/silence-filler"
$Root = Split-Path -Parent $PSScriptRoot
$InitFile = Join-Path $Root "silence_filler\__init__.py"
$InitText = Get-Content -Path $InitFile -Raw -Encoding UTF8

if ($InitText -notmatch '__version__\s*=\s*"([^"]+)"') {
    throw "Version konnte in silence_filler\__init__.py nicht gefunden werden."
}
$Version = $Matches[1]
$Tag = "v$Version"
$Exe = Join-Path $Root "dist\SilenceFiller.exe"

if (-not (Test-Path $Exe)) {
    throw "dist\SilenceFiller.exe fehlt. Bitte zuerst build.ps1 ausfuehren."
}

$Hash = (Get-FileHash -Path $Exe -Algorithm SHA256).Hash.ToLowerInvariant()
$HashFile = Join-Path $Root "dist\SilenceFiller.exe.sha256"
Set-Content -Path $HashFile -Value "$Hash  SilenceFiller.exe" -Encoding ASCII

if (-not $Notes) {
    $Notes = "Silence Filler $Version"
}

$ErrorActionPreference = "Continue"
& gh release view $Tag --repo $Repo *> $null
$releaseExists = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"
if ($releaseExists) {
    throw "Release $Tag existiert bereits."
}

Write-Host "Release $Tag wird veroeffentlicht ..."
$releaseArgs = @(
    "release", "create", $Tag, $Exe, $HashFile,
    "--repo", $Repo,
    "--title", "Silence Filler $Version",
    "--notes", $Notes
)
if ($Draft) {
    $releaseArgs += "--draft"
}
& gh @releaseArgs
if ($LASTEXITCODE -ne 0) {
    throw "gh release create fehlgeschlagen."
}
Write-Host "Release $Tag ist online."
