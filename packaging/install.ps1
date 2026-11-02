[CmdletBinding()]
param(
    [switch]$NoAutostart,
    [switch]$NoLaunch,
    [switch]$NoDesktopShortcuts
)

$ErrorActionPreference = "Stop"

$AppName = "Silence Filler"
$AppId = "3u2t.SilenceFiller"
$Version = "1.2.0"

$Root = Split-Path -Parent $PSScriptRoot
$SourceExe = Join-Path $Root "dist\SilenceFiller.exe"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\Silence Filler"
$InstalledExe = Join-Path $InstallDir "SilenceFiller.exe"
$DataDir = Join-Path $env:APPDATA $AppName
$StartMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$StartMenuShortcut = Join-Path $StartMenuDir "$AppName.lnk"
$StartupShortcut = Join-Path $StartMenuDir "Startup\$AppName.lnk"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$EnableShortcut = Join-Path $DesktopDir "$AppName aktivieren.lnk"
$DisableShortcut = Join-Path $DesktopDir "$AppName deaktivieren.lnk"
$DisabledIcon = Join-Path $InstallDir "silence-filler-off.ico"

if (-not (Test-Path $SourceExe)) {
    throw "SilenceFiller.exe fehlt. Bitte zuerst build.ps1 ausfuehren."
}

Write-Host "Silence Filler wird installiert ..."

# Stop a running copy so the executable can be replaced. This also covers the
# old development launcher that runs app.py through pythonw.exe.
Get-Process -Name "SilenceFiller" -ErrorAction SilentlyContinue | Stop-Process -Force
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*silence-filler*app.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 700

New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

Copy-Item -Path $SourceExe -Destination $InstalledExe -Force
Copy-Item -Path (Join-Path $Root "README.md") -Destination (Join-Path $InstallDir "README.md") -Force
Copy-Item -Path (Join-Path $Root "LICENSE") -Destination (Join-Path $InstallDir "LICENSE") -Force
Copy-Item -Path (Join-Path $PSScriptRoot "uninstall.ps1") -Destination (Join-Path $InstallDir "uninstall.ps1") -Force
$disabledIconSource = Join-Path $Root "assets\silence-filler-off.ico"
if (Test-Path $disabledIconSource) {
    Copy-Item -Path $disabledIconSource -Destination $DisabledIcon -Force
}

Set-Content -Path (Join-Path $InstallDir ".silence-filler-install") -Value $Version -Encoding ASCII

# Keep the settings from the development copy on the first real install.
$sourceConfig = Join-Path $Root "config.json"
$targetConfig = Join-Path $DataDir "config.json"
if ((Test-Path $sourceConfig) -and -not (Test-Path $targetConfig)) {
    Copy-Item -Path $sourceConfig -Destination $targetConfig -Force
    Write-Host "Vorhandene Einstellungen wurden uebernommen."
}

$shell = New-Object -ComObject WScript.Shell

$shortcut = $shell.CreateShortcut($StartMenuShortcut)
$shortcut.TargetPath = $InstalledExe
$shortcut.Arguments = "--settings"
$shortcut.WorkingDirectory = $InstallDir
$shortcut.WindowStyle = 1
$shortcut.Description = "Spotify bei Stille automatisch starten"
$shortcut.IconLocation = "$InstalledExe,0"
$shortcut.Save()

if ($NoDesktopShortcuts) {
    Remove-Item -Path $EnableShortcut -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $DisableShortcut -Force -ErrorAction SilentlyContinue
} else {
    $enableLink = $shell.CreateShortcut($EnableShortcut)
    $enableLink.TargetPath = $InstalledExe
    $enableLink.Arguments = "--enable"
    $enableLink.WorkingDirectory = $InstallDir
    $enableLink.WindowStyle = 7
    $enableLink.Description = "Autofill einschalten"
    $enableLink.IconLocation = "$InstalledExe,0"
    $enableLink.Save()

    $disableLink = $shell.CreateShortcut($DisableShortcut)
    $disableLink.TargetPath = $InstalledExe
    $disableLink.Arguments = "--disable"
    $disableLink.WorkingDirectory = $InstallDir
    $disableLink.WindowStyle = 7
    $disableLink.Description = "Autofill ausschalten"
    if (Test-Path $DisabledIcon) {
        $disableLink.IconLocation = "$DisabledIcon,0"
    } else {
        $disableLink.IconLocation = "$InstalledExe,0"
    }
    $disableLink.Save()
}

if ($NoAutostart) {
    Remove-Item -Path $StartupShortcut -Force -ErrorAction SilentlyContinue
} else {
    $autostart = $shell.CreateShortcut($StartupShortcut)
    $autostart.TargetPath = $InstalledExe
    $autostart.Arguments = "--background"
    $autostart.WorkingDirectory = $InstallDir
    $autostart.WindowStyle = 7
    $autostart.Description = "Silence Filler im Hintergrund starten"
    $autostart.IconLocation = "$InstalledExe,0"
    $autostart.Save()
}

# Best effort: give the shortcuts the same identity as the running process.
# This keeps taskbar pinning and notifications grouped under one app.
$appIdCode = @'
using System;
using System.Runtime.InteropServices;

public static class SilenceFillerAppId
{
    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    public struct PropertyKey
    {
        public Guid fmtid;
        public uint pid;
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct PropVariant
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr pointerValue;
    }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        void GetCount(out uint cProps);
        void GetAt(uint iProp, out PropertyKey pkey);
        void GetValue(ref PropertyKey key, out PropVariant pv);
        void SetValue(ref PropertyKey key, ref PropVariant pv);
        void Commit();
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SHGetPropertyStoreFromParsingName(
        string pszPath, IntPtr pbc, uint flags, ref Guid riid,
        [MarshalAs(UnmanagedType.Interface)] out IPropertyStore ppv);

    public static void Set(string shortcutPath, string appId)
    {
        Guid iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
        IPropertyStore store;
        SHGetPropertyStoreFromParsingName(shortcutPath, IntPtr.Zero, 2, ref iid, out store);
        PropertyKey key = new PropertyKey();
        key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
        key.pid = 5;
        PropVariant value = new PropVariant();
        value.vt = 31;
        value.pointerValue = Marshal.StringToCoTaskMemUni(appId);
        try
        {
            store.SetValue(ref key, ref value);
            store.Commit();
        }
        finally
        {
            Marshal.FreeCoTaskMem(value.pointerValue);
            Marshal.ReleaseComObject(store);
        }
    }
}
'@
try {
    Add-Type -TypeDefinition $appIdCode -Language CSharp
    [SilenceFillerAppId]::Set($StartMenuShortcut, $AppId)
    if (Test-Path $StartupShortcut) {
        [SilenceFillerAppId]::Set($StartupShortcut, $AppId)
    }
    if (Test-Path $EnableShortcut) {
        [SilenceFillerAppId]::Set($EnableShortcut, $AppId)
    }
    if (Test-Path $DisableShortcut) {
        [SilenceFillerAppId]::Set($DisableShortcut, $AppId)
    }
} catch {
    Write-Warning "App-ID konnte nicht gesetzt werden: $($_.Exception.Message)"
}

# Register under Settings > Apps so it can be removed like any other program.
$uninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SilenceFiller"
New-Item -Path $uninstallKey -Force | Out-Null
$installedSize = (Get-ChildItem $InstallDir -Recurse -File | Measure-Object Length -Sum).Sum
$uninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\uninstall.ps1`""
$quietUninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$InstallDir\uninstall.ps1`" -Quiet"
$uninstallStringProps = @{
    DisplayName = $AppName
    DisplayVersion = $Version
    Publisher = "cash"
    DisplayIcon = "$InstalledExe,0"
    InstallLocation = $InstallDir
    UninstallString = $uninstallString
    QuietUninstallString = $quietUninstallString
    InstallDate = (Get-Date -Format "yyyyMMdd")
}
foreach ($name in $uninstallStringProps.Keys) {
    New-ItemProperty -Path $uninstallKey -Name $name -Value $uninstallStringProps[$name] -PropertyType String -Force | Out-Null
}
$uninstallDwordProps = @{
    EstimatedSize = [int]($installedSize / 1KB)
    NoModify = 1
    NoRepair = 1
}
foreach ($name in $uninstallDwordProps.Keys) {
    New-ItemProperty -Path $uninstallKey -Name $name -Value $uninstallDwordProps[$name] -PropertyType DWord -Force | Out-Null
}

# Lets Win+R and the Apps search resolve SilenceFiller.exe.
$appPathKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\SilenceFiller.exe"
New-Item -Path $appPathKey -Force | Out-Null
Set-Item -Path $appPathKey -Value $InstalledExe
New-ItemProperty -Path $appPathKey -Name "Path" -Value $InstallDir -PropertyType String -Force | Out-Null

# Nudge Explorer so the new Start Menu entry is picked up right away.
try {
    Start-Process -FilePath "ie4uinit.exe" -ArgumentList "-show" -WindowStyle Hidden -Wait -ErrorAction SilentlyContinue
} catch {
}

Write-Host ""
Write-Host "Installiert nach: $InstallDir"
Write-Host "Startmenue:       $StartMenuShortcut"
if (-not $NoAutostart) {
    Write-Host "Autostart:        $StartupShortcut"
}
if (-not $NoDesktopShortcuts) {
    Write-Host "Desktop:          $EnableShortcut"
    Write-Host "                  $DisableShortcut"
}
Write-Host "Einstellungen:    $DataDir"
Write-Host ""
Write-Host "Silence Filler taucht jetzt in der Windows-Suche auf."

if (-not $NoLaunch) {
    Start-Process -FilePath $InstalledExe -ArgumentList "--settings" -WorkingDirectory $InstallDir
}
