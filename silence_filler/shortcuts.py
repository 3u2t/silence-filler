from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

APP_NAME = "Silence Filler"
APP_ID = "3u2t.SilenceFiller"
_SHCNE_ASSOCCHANGED = 0x08000000


def _start_menu_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is not set")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def start_menu_shortcut_path() -> Path:
    return _start_menu_dir() / f"{APP_NAME}.lnk"


def startup_shortcut_path() -> Path:
    return _start_menu_dir() / "Startup" / f"{APP_NAME}.lnk"


def _launch_target() -> tuple[str, str, str]:
    """Return (executable, fixed arguments, working directory)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), "", str(exe.parent)

    app = Path(__file__).resolve().parent.parent / "app.py"
    python = Path(sys.executable).resolve()
    pythonw = python.with_name("pythonw.exe")
    if pythonw.exists():
        python = pythonw
    return str(python), f'"{app}"', str(app.parent)


def _icon_location() -> str:
    if getattr(sys, "frozen", False):
        return f"{Path(sys.executable).resolve()},0"
    icon = Path(__file__).resolve().parent.parent / "assets" / "silence-filler.ico"
    if icon.exists():
        return f"{icon},0"
    return f"{Path(sys.executable).resolve()},0"


def _notify_shell() -> None:
    try:
        ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, 0, None, None)
    except Exception:
        pass


def create_shortcut(
    path: Path,
    arguments: str = "",
    description: str = "",
    window_style: int = 1,
) -> None:
    import comtypes.client

    path.parent.mkdir(parents=True, exist_ok=True)
    target, fixed_args, workdir = _launch_target()
    all_args = " ".join(part for part in (fixed_args, arguments) if part)

    # dynamic=True is required here: without it comtypes only returns a raw
    # IDispatch pointer, which has properties but no Save() method.
    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    shortcut = shell.CreateShortcut(str(path))
    shortcut.TargetPath = target
    shortcut.Arguments = all_args
    shortcut.WorkingDirectory = workdir
    shortcut.WindowStyle = window_style
    shortcut.Description = description or APP_NAME
    shortcut.IconLocation = _icon_location()
    shortcut.Save()
    if not path.is_file():
        raise RuntimeError("Windows hat die Verknüpfung nicht angelegt.")
    _notify_shell()


def remove_shortcut(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    _notify_shell()


def is_autostart_enabled() -> bool:
    return startup_shortcut_path().exists()


def set_autostart(enabled: bool) -> None:
    path = startup_shortcut_path()
    if enabled:
        create_shortcut(
            path,
            arguments="--background",
            description="Silence Filler im Hintergrund starten",
            window_style=7,
        )
    else:
        remove_shortcut(path)
