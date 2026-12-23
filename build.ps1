$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Die virtuelle Python-Umgebung fehlt. Bitte zuerst setup.bat ausfuehren."
}

& $python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller wird installiert ..."
    & $python -m pip install pyinstaller
}

Write-Host "Icon wird erzeugt ..."
& $python "tools\make_icon.py"

Write-Host "SilenceFiller.exe wird gebaut ..."
& $python -m PyInstaller --noconfirm --clean "packaging\SilenceFiller.spec"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller ist fehlgeschlagen (Exitcode $LASTEXITCODE)."
}

$exe = Join-Path $root "dist\SilenceFiller.exe"
if (-not (Test-Path $exe)) {
    throw "Der Build ist fehlgeschlagen: $exe fehlt."
}

$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host ""
Write-Host "Fertig: $exe ($size MB)"
Write-Host "Installieren mit: powershell -ExecutionPolicy Bypass -File .\packaging\install.ps1"
