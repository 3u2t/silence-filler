from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

REPO = "3u2t/silence-filler"
RELEASES_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
EXE_ASSET_NAME = "SilenceFiller.exe"
CHECKSUM_ASSET_NAME = "SilenceFiller.exe.sha256"
INSTALL_MARKER_NAME = ".silence-filler-install"
BACKUP_NAME = "SilenceFiller.old.exe"

STARTUP_DELAY_SECONDS = 8.0
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
REQUEST_TIMEOUT = 20.0
DOWNLOAD_TIMEOUT = 60.0
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
CHUNK_SIZE = 256 * 1024


class UpdateError(Exception):
    """An update check, download or installation step failed."""


@dataclass
class UpdateInfo:
    version: str
    tag: str
    download_url: str
    checksum_url: str
    page_url: str = ""
    size: int = 0
    notes: str = ""


def _user_agent() -> str:
    return f"SilenceFiller/{__version__}"


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    return {
        "User-Agent": _user_agent(),
        "Accept": accept,
    }


def parse_version(value: str | None) -> tuple[int, ...] | None:
    """Turn a version string or release tag into a numeric tuple.

    Only stable numeric versions are accepted (``1.7.0``, ``v1.7.0``). Anything
    with suffixes such as ``-beta`` is ignored so unfinished builds never get
    pushed as an update.
    """
    text = str(value or "").strip()
    if text[:1].lower() == "v":
        text = text[1:]
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _same_version(left: tuple[int, ...], right: tuple[int, ...]) -> bool:
    length = max(4, len(left), len(right))
    padded_left = left + (0,) * (length - len(left))
    padded_right = right + (0,) * (length - len(right))
    return padded_left == padded_right


def _request(url: str, timeout: float):
    request = urllib.request.Request(url, headers=_headers())
    return urllib.request.urlopen(request, timeout=timeout)


def check_for_update(
    current_version: str = __version__, timeout: float = REQUEST_TIMEOUT
) -> UpdateInfo | None:
    """Return the newest GitHub release if it is newer than this build."""
    try:
        with _request(RELEASES_API_URL, timeout) as response:
            raw = response.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise UpdateError(f"GitHub antwortet mit HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Keine Verbindung zu GitHub: {exc.reason}") from exc
    except OSError as exc:
        raise UpdateError(f"Update-Abfrage fehlgeschlagen: {exc}") from exc

    try:
        release = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("GitHub hat eine ungültige Antwort geliefert.") from exc
    if not isinstance(release, dict):
        raise UpdateError("GitHub hat eine ungültige Antwort geliefert.")
    if release.get("draft") or release.get("prerelease"):
        return None

    tag = str(release.get("tag_name") or "").strip()
    remote = parse_version(tag)
    if remote is None:
        return None
    local = parse_version(current_version)
    if local is None:
        raise UpdateError(f"Installierte Version {current_version!r} ist ungültig.")
    if remote <= local:
        return None

    exe_url = ""
    checksum_url = ""
    size = 0
    assets = release.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip().lower()
            url = str(asset.get("browser_download_url") or "").strip()
            if not url:
                continue
            if name == EXE_ASSET_NAME.lower():
                exe_url = url
                try:
                    size = int(asset.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
            elif name == CHECKSUM_ASSET_NAME.lower():
                checksum_url = url

    if not exe_url:
        raise UpdateError(f"Release {tag} enthält keine {EXE_ASSET_NAME}.")
    if not checksum_url:
        raise UpdateError(
            f"Release {tag} enthält keine Prüfsumme ({CHECKSUM_ASSET_NAME})."
        )

    return UpdateInfo(
        version=".".join(str(part) for part in remote),
        tag=tag,
        download_url=exe_url,
        checksum_url=checksum_url,
        page_url=str(release.get("html_url") or ""),
        size=size,
        notes=str(release.get("body") or ""),
    )


def _read_checksum(url: str, timeout: float = REQUEST_TIMEOUT) -> str:
    try:
        with _request(url, timeout) as response:
            text = response.read(16 * 1024).decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        raise UpdateError(f"Prüfsumme konnte nicht geladen werden: {exc}") from exc
    except OSError as exc:
        raise UpdateError(f"Prüfsumme konnte nicht geladen werden: {exc}") from exc
    match = re.search(r"\b([0-9a-fA-F]{64})\b", text)
    if not match:
        raise UpdateError("Die Update-Prüfsumme hat ein ungültiges Format.")
    return match.group(1).lower()


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", ctypes.c_uint32),
        ("dwStrucVersion", ctypes.c_uint32),
        ("dwFileVersionMS", ctypes.c_uint32),
        ("dwFileVersionLS", ctypes.c_uint32),
        ("dwProductVersionMS", ctypes.c_uint32),
        ("dwProductVersionLS", ctypes.c_uint32),
        ("dwFileFlagsMask", ctypes.c_uint32),
        ("dwFileFlags", ctypes.c_uint32),
        ("dwFileOS", ctypes.c_uint32),
        ("dwFileType", ctypes.c_uint32),
        ("dwFileSubtype", ctypes.c_uint32),
        ("dwFileDateMS", ctypes.c_uint32),
        ("dwFileDateLS", ctypes.c_uint32),
    ]


def _pe_file_version(path: Path) -> tuple[int, ...] | None:
    """Read the numeric file version embedded in a Windows executable."""
    try:
        version = ctypes.WinDLL("version", use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        version.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
        version.GetFileVersionInfoW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        version.GetFileVersionInfoW.restype = ctypes.c_bool
        version.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        version.VerQueryValueW.restype = ctypes.c_bool

        ignored = ctypes.c_uint32(0)
        size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(ignored))
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
            return None
        pointer = ctypes.c_void_p()
        length = ctypes.c_uint32(0)
        if not version.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
        ):
            return None
        info = ctypes.cast(pointer, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        if info.dwSignature != 0xFEEF04BD:
            return None
        return (
            info.dwFileVersionMS >> 16,
            info.dwFileVersionMS & 0xFFFF,
            info.dwFileVersionLS >> 16,
            info.dwFileVersionLS & 0xFFFF,
        )
    except Exception:
        return None


def _download_to(info: UpdateInfo, destination: Path, timeout: float) -> None:
    request = urllib.request.Request(info.download_url, headers=_headers("*/*"))
    with urllib.request.urlopen(request, timeout=timeout) as response, open(
        destination, "wb"
    ) as handle:
        while True:
            chunk = response.read(CHUNK_SIZE)
            if not chunk:
                break
            handle.write(chunk)


def download_update(
    info: UpdateInfo, exe_path: Path, timeout: float = DOWNLOAD_TIMEOUT
) -> Path:
    """Download the release executable next to the installed one and verify it."""
    checksum = _read_checksum(info.checksum_url)
    target_dir = exe_path.parent
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix="SilenceFiller.update.", suffix=".tmp", dir=str(target_dir)
        )
        os.close(fd)
    except OSError as exc:
        raise UpdateError(f"Update kann nicht gespeichert werden: {exc}") from exc
    temp_path = Path(temp_name)
    try:
        try:
            _download_to(info, temp_path, timeout)
        except urllib.error.URLError as exc:
            raise UpdateError(f"Update-Download fehlgeschlagen: {exc}") from exc
        except OSError as exc:
            raise UpdateError(f"Update-Download fehlgeschlagen: {exc}") from exc

        size = temp_path.stat().st_size
        if size <= 0:
            raise UpdateError("Das heruntergeladene Update ist leer.")
        if size > MAX_DOWNLOAD_BYTES:
            raise UpdateError("Das heruntergeladene Update ist unerwartet groß.")

        digest = hashlib.sha256()
        with open(temp_path, "rb") as handle:
            header = handle.read(2)
            digest.update(header)
            while True:
                chunk = handle.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        if digest.hexdigest() != checksum:
            raise UpdateError("Die Prüfsumme des Updates stimmt nicht.")
        if header != b"MZ":
            raise UpdateError("Die heruntergeladene Datei ist kein Windows-Programm.")

        expected = parse_version(info.version)
        actual = _pe_file_version(temp_path)
        if expected is None or actual is None or not _same_version(actual, expected):
            raise UpdateError(
                "Die Version der heruntergeladenen Datei passt nicht zum Release."
            )
        return temp_path
    except Exception:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _swap_in(new_exe: Path, exe_path: Path) -> Path:
    """Move the running executable aside and put ``new_exe`` in its place."""
    backup = exe_path.with_name(BACKUP_NAME)
    try:
        if backup.exists():
            backup.unlink()
    except OSError as exc:
        raise UpdateError(
            f"Alte Update-Sicherung konnte nicht entfernt werden: {exc}"
        ) from exc
    try:
        os.replace(exe_path, backup)
    except OSError as exc:
        raise UpdateError(
            f"Laufendes Programm konnte nicht umbenannt werden: {exc}"
        ) from exc
    try:
        os.replace(new_exe, exe_path)
    except OSError as exc:
        try:
            os.replace(backup, exe_path)
        except OSError:
            pass
        raise UpdateError(f"Update konnte nicht eingesetzt werden: {exc}") from exc
    return backup


def _launch_updated(exe_path: Path, wait_pid: int) -> None:
    args = [str(exe_path), "--background", "--wait-pid", str(wait_pid)]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    # A frozen PyInstaller app passes its private runtime environment on to
    # child processes. The new instance must extract into its own folder so
    # the outgoing process does not delete its files when it exits.
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for key in list(env):
        if key == "_MEIPASS2" or key.startswith("_PYI_"):
            env.pop(key, None)
    subprocess.Popen(
        args,
        cwd=str(exe_path.parent),
        env=env,
        close_fds=True,
        creationflags=flags,
    )


def install_update(
    info: UpdateInfo,
    exe_path: Path,
    wait_pid: int,
    log: logging.Logger,
    timeout: float = DOWNLOAD_TIMEOUT,
) -> None:
    """Download, verify and install an update, then launch the new instance.

    The new process waits for this one to exit before taking the single
    instance mutex. The caller is expected to quit the running app afterwards.
    """
    new_exe = download_update(info, exe_path, timeout)
    size = new_exe.stat().st_size
    backup = _swap_in(new_exe, exe_path)
    try:
        _launch_updated(exe_path, wait_pid)
    except Exception as exc:
        # Put the previous executable back so the next start still works.
        try:
            failed = exe_path.with_name("SilenceFiller.failed.exe")
            if failed.exists():
                failed.unlink()
            os.replace(exe_path, failed)
            os.replace(backup, exe_path)
            failed.unlink()
        except OSError:
            log.exception("Could not roll back the failed update")
        raise UpdateError(f"Neue Version konnte nicht gestartet werden: {exc}") from exc
    log.info("Update %s installed (%d bytes); new instance is starting", info.version, size)


def cleanup_leftovers(exe_path: Path) -> None:
    """Remove files left behind by an earlier update (best effort)."""
    directory = exe_path.parent
    candidates = [directory / BACKUP_NAME, directory / "SilenceFiller.failed.exe"]
    try:
        candidates.extend(directory.glob("SilenceFiller.update.*.tmp"))
    except OSError:
        pass
    for path in candidates:
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            continue


class UpdateManager:
    """Checks for updates in the background and installs them when allowed."""

    def __init__(
        self,
        cfg,
        log: logging.Logger,
        request_quit=None,
    ):
        self.cfg = cfg
        self.log = log
        self._request_quit = request_quit
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._check_lock = threading.Lock()
        self._install_lock = threading.Lock()
        self.last_check_at: float | None = None
        self.last_error: str | None = None

    @staticmethod
    def installed_exe() -> Path | None:
        """The exe path if this is the installed app (not a source checkout)."""
        if not getattr(sys, "frozen", False):
            return None
        exe_path = Path(sys.executable)
        if (exe_path.parent / INSTALL_MARKER_NAME).is_file():
            return exe_path
        return None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._loop, name="auto-update", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def check(self) -> UpdateInfo | None:
        """Ask GitHub for a newer release. Raises UpdateError on failure."""
        if not self._check_lock.acquire(blocking=False):
            raise UpdateError("Es läuft bereits eine Update-Suche.")
        try:
            try:
                info = check_for_update(__version__)
            except UpdateError as exc:
                self.last_error = str(exc)
                raise
            finally:
                self.last_check_at = time.time()
            self.last_error = None
            if info is None:
                self.log.info("Up to date (Silence Filler %s)", __version__)
            else:
                self.log.info(
                    "Update %s available (installed %s)", info.version, __version__
                )
            return info
        finally:
            self._check_lock.release()

    def install(self, info: UpdateInfo) -> None:
        """Download and install ``info``; the caller must restart afterwards."""
        exe_path = self.installed_exe()
        if exe_path is None:
            raise UpdateError(
                "Updates können nur in der installierten App installiert werden."
            )
        if not self._install_lock.acquire(blocking=False):
            raise UpdateError("Ein Update wird bereits installiert.")
        try:
            self.log.info("Downloading update %s", info.version)
            install_update(info, exe_path, os.getpid(), self.log)
            self.last_error = None
        except UpdateError as exc:
            self.last_error = str(exc)
            raise
        finally:
            self._install_lock.release()

    def restart(self) -> None:
        if self._request_quit is not None:
            self._request_quit()

    def _loop(self) -> None:
        if self._stop.wait(STARTUP_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            try:
                if self.cfg.auto_update_enabled:
                    if self.installed_exe() is None:
                        self.log.debug(
                            "Automatic update skipped: not an installed build"
                        )
                    else:
                        info = self.check()
                        if info is not None:
                            self.install(info)
                            self.restart()
                            return
            except UpdateError as exc:
                self.last_error = str(exc)
                self.log.warning("Automatic update failed: %s", exc)
            except Exception as exc:
                self.last_error = str(exc)
                self.log.exception("Automatic update crashed")
            if self._stop.wait(CHECK_INTERVAL_SECONDS):
                return
