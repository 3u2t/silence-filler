[CmdletBinding()]
param(
    [switch]$Quiet,
    [switch]$RemoveSettings
)

$ErrorActionPreference = "Stop"

$AppName = "Silence Filler"
$InstallDir = $PSScriptRoot
$Marker = Join-Path $InstallDir ".silence-filler-install"
$InstalledExe = Join-Path $InstallDir "SilenceFiller.exe"
$DataDir = Join-Path $env:APPDATA $AppName
$StartMenuShortcut = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$AppName.lnk"
$StartupShortcut = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\$AppName.lnk"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$EnableShortcut = Join-Path $DesktopDir "$AppName aktivieren.lnk"
$DisableShortcut = Join-Path $DesktopDir "$AppName deaktivieren.lnk"

if (-not (Test-Path $Marker)) {
    throw "Dieser Ordner ist keine Silence-Filler-Installation: $InstallDir"
}

if (-not $Quiet) {
    Write-Host "Silence Filler wird entfernt ..."
}

if (Test-Path $InstalledExe) {
    try {
        Start-Process -FilePath $InstalledExe -ArgumentList "--quit" -Wait -WindowStyle Hidden -ErrorAction SilentlyContinue
    } catch {
    }
}
Start-Sleep -Milliseconds 800
Get-Process -Name "SilenceFiller" -ErrorAction SilentlyContinue | Stop-Process -Force

Remove-Item -Path $StartMenuShortcut -Force -ErrorAction SilentlyContinue
Remove-Item -Path $StartupShortcut -Force -ErrorAction SilentlyContinue
Remove-Item -Path $EnableShortcut -Force -ErrorAction SilentlyContinue
Remove-Item -Path $DisableShortcut -Force -ErrorAction SilentlyContinue
Remove-Item -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SilenceFiller" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\SilenceFiller.exe" -Recurse -Force -ErrorAction SilentlyContinue

if ($RemoveSettings) {
    Remove-Item -Path $DataDir -Recurse -Force -ErrorAction SilentlyContinue
}

try {
    Start-Process -FilePath "ie4uinit.exe" -ArgumentList "-show" -WindowStyle Hidden -Wait -ErrorAction SilentlyContinue
} catch {
}

# The uninstaller itself lives in the folder it is deleting. Remove everything
# it can, then let cmd finish the job after this process has exited.
Set-Location $env:TEMP
try {
    Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction Stop
} catch {
    $command = 'timeout /t 1 /nobreak >nul & rmdir /s /q "{0}"' -f $InstallDir
    Start-Process -FilePath $env:ComSpec -ArgumentList "/c", $command -WindowStyle Hidden
}

if (-not $Quiet) {
    Write-Host ""
    if ($RemoveSettings) {
        Write-Host "Silence Filler und die Einstellungen wurden entfernt."
    } else {
        Write-Host "Silence Filler wurde entfernt. Die Einstellungen bleiben erhalten."
    }
    Read-Host "Zum Schliessen Enter druecken"
}
