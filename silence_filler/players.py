from __future__ import annotations

import os
from pathlib import Path

import psutil

SPOTIFY = "spotify"
RUSTIFY = "rustify"
AUTO = "auto"

CLIENTS = (SPOTIFY, RUSTIFY)
CLIENT_LABELS = {SPOTIFY: "Spotify", RUSTIFY: "Rustify"}
PROCESS_NAMES = {SPOTIFY: "spotify.exe", RUSTIFY: "rustify.exe"}
ALWAYS_EXEMPT_PROCESSES = ("spotify.exe", "rustify.exe")


def normalize_client(value: object) -> str:
    text = str(value or "").strip().lower()
    if text in CLIENTS:
        return text
    return AUTO


def client_for_process_name(name: str | None) -> str | None:
    lower = (name or "").strip().lower()
    for client, process_name in PROCESS_NAMES.items():
        if lower == process_name:
            return client
    return None


def client_for_app_id(app_id: str | None) -> str | None:
    """Map an SMTC app id to a supported music client.

    Spotify uses ids containing "spotify" (for example Spotify.exe or the
    Store package id). Rustify currently registers its session as
    "Rustify.exe", so matching the name covers it and future variants.
    """
    value = (app_id or "").strip().lower()
    if "rustify" in value:
        return RUSTIFY
    if "spotify" in value:
        return SPOTIFY
    return None


def client_for_path(path: str | os.PathLike[str] | None) -> str | None:
    if not path:
        return None
    return client_for_process_name(Path(path).name)


def _rustify_registry_path() -> Path | None:
    try:
        import winreg
    except ImportError:
        return None

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Rustify"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, key_path) as key:
                location = ""
                try:
                    location, _ = winreg.QueryValueEx(key, "InstallLocation")
                except OSError:
                    pass
                if location:
                    candidate = Path(str(location).strip().strip('"')) / "Rustify.exe"
                    if candidate.is_file():
                        return candidate
                try:
                    icon, _ = winreg.QueryValueEx(key, "DisplayIcon")
                except OSError:
                    icon = ""
                if icon:
                    candidate = Path(str(icon).split(",", 1)[0].strip().strip('"'))
                    if candidate.is_file() and candidate.name.lower() == "rustify.exe":
                        return candidate
        except OSError:
            continue
    return None


def _known_install_paths(client: str) -> list[Path]:
    paths: list[Path] = []
    if client == RUSTIFY:
        local = os.environ.get("LOCALAPPDATA")
        if local:
            paths.append(Path(local) / "Programs" / "Rustify" / "Rustify.exe")
        registry_path = _rustify_registry_path()
        if registry_path is not None:
            paths.append(registry_path)
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if base:
                paths.append(Path(base) / "Rustify" / "Rustify.exe")
    elif client == SPOTIFY:
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(Path(appdata) / "Spotify" / "Spotify.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            paths.append(Path(local) / "Microsoft" / "WindowsApps" / "Spotify.exe")
    return paths


def find_installed_path(client: str) -> Path | None:
    for path in _known_install_paths(client):
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def default_player_path() -> str:
    """Default path: Rustify if installed, then Spotify, then the old default."""
    for client in (RUSTIFY, SPOTIFY):
        detected = find_installed_path(client)
        if detected is not None:
            return str(detected)
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return ""
    return str(Path(appdata) / "Spotify" / "Spotify.exe")


def _is_file(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return path.is_file()
    except OSError:
        return False


def resolve_launch_path(
    configured: str, player: str
) -> tuple[str, Path] | None:
    """Pick the client and executable Silence Filler should launch.

    An explicit player selection only accepts that client. In automatic mode a
    valid configured path wins; if it is missing (for example an old Spotify
    path after switching to Rustify), Rustify is preferred over Spotify.
    """
    wanted = normalize_client(player)
    configured_text = str(configured or "").strip()
    configured_path = Path(configured_text) if configured_text else None

    if wanted != AUTO:
        if (
            configured_path is not None
            and client_for_path(configured_path) == wanted
            and _is_file(configured_path)
        ):
            return wanted, configured_path
        detected = find_installed_path(wanted)
        if detected is not None:
            return wanted, detected
        if configured_path is not None and _is_file(configured_path):
            configured_client = client_for_path(configured_path)
            if configured_client is None or configured_client == wanted:
                return wanted, configured_path
        return None

    if configured_path is not None and _is_file(configured_path):
        inferred = client_for_path(configured_path)
        # A custom executable name is still accepted; assume Spotify for a
        # legacy custom path, otherwise the name identifies the client.
        return inferred or SPOTIFY, configured_path

    for client in (RUSTIFY, SPOTIFY):
        detected = find_installed_path(client)
        if detected is not None:
            return client, detected
    return None


def running_clients() -> set[str]:
    found: set[str] = set()
    for proc in psutil.process_iter(["name"]):
        try:
            client = client_for_process_name(proc.info.get("name"))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if client is not None:
            found.add(client)
    return found
