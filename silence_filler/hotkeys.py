from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
}

_KEYS: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
}
for _index in range(1, 25):
    _KEYS[f"f{_index}"] = 0x70 + _index - 1
for _index in range(10):
    _KEYS[str(_index)] = 0x30 + _index
for _code in range(ord("a"), ord("z") + 1):
    _KEYS[chr(_code)] = _code - 32


def parse_hotkey(value: str) -> tuple[int, int] | None:
    """Turn "ctrl+alt+shift+a" into (modifier flags, virtual key code)."""
    text = (value or "").strip().lower()
    if not text:
        return None

    parts = [part for part in text.replace("-", "+").replace(" ", "+").split("+") if part]
    modifiers = 0
    key: int | None = None

    for part in parts:
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
        elif part in _KEYS:
            if key is not None:
                raise ValueError("es ist mehr als eine Taste angegeben")
            key = _KEYS[part]
        else:
            raise ValueError(f"unbekannte Taste: {part}")

    if key is None:
        raise ValueError("es fehlt eine Taste (z. B. a oder f9)")
    if not modifiers:
        raise ValueError("mindestens Ctrl, Alt, Shift oder Win verwenden")
    return modifiers, key


class _HotkeyThread(threading.Thread):
    def __init__(self, specs, callback):
        super().__init__(name="hotkey-listener", daemon=True)
        self._specs = specs
        self._callback = callback
        self._ready = threading.Event()
        self._thread_id: int | None = None
        self.errors: list[str] = []

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            log.exception("Hotkey listener crashed")
        finally:
            self._ready.set()

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostThreadMessageW.restype = wintypes.BOOL

        self._thread_id = int(kernel32.GetCurrentThreadId())
        message = wintypes.MSG()
        # Make sure the thread owns a message queue before it is advertised.
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)

        registered: list[int] = []
        for hotkey_id, modifiers, virtual_key, _action, label in self._specs:
            if user32.RegisterHotKey(
                None, hotkey_id, modifiers | MOD_NOREPEAT, virtual_key
            ):
                registered.append(hotkey_id)
            else:
                error = ctypes.get_last_error()
                hint = (
                    " (bereits von einem anderen Programm belegt)"
                    if error == ERROR_HOTKEY_ALREADY_REGISTERED
                    else ""
                )
                self.errors.append(f"{label}: konnte nicht registriert werden{hint}")

        self._ready.set()

        try:
            while True:
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0 or result == -1:
                    break
                if message.message != WM_HOTKEY:
                    continue
                hotkey_id = int(message.wParam)
                for registered_id, _mods, _key, action, _label in self._specs:
                    if hotkey_id == registered_id:
                        self._callback(action)
                        break
        finally:
            for hotkey_id in registered:
                user32.UnregisterHotKey(None, hotkey_id)

    def wait_ready(self, timeout: float = 2.0) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        if self._thread_id is None:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostThreadMessageW.restype = wintypes.BOOL
        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)


_lock = threading.Lock()
_thread: _HotkeyThread | None = None


def start(filler) -> list[str]:
    """Register the configured hotkeys for the first time."""
    return reload(filler)


def reload(filler) -> list[str]:
    """Apply the current config, returning human-readable registration errors."""
    stop()

    cfg = filler.cfg
    entries = (
        ("enable", "Aktivieren", getattr(cfg, "hotkey_enable", "")),
        ("disable", "Deaktivieren", getattr(cfg, "hotkey_disable", "")),
    )
    specs = []
    errors: list[str] = []
    used: dict[tuple[int, int], str] = {}

    for index, (action, label, value) in enumerate(entries, start=1):
        try:
            parsed = parse_hotkey(value)
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
            continue
        if parsed is None:
            continue
        if parsed in used:
            errors.append(f"{label}: gleiche Kombination wie {used[parsed]}")
            continue
        used[parsed] = label
        modifiers, virtual_key = parsed
        specs.append((index, modifiers, virtual_key, action, label))

    if specs:
        thread = _HotkeyThread(
            specs, lambda action: filler.set_enabled(action == "enable")
        )
        thread.start()
        if not thread.wait_ready() or not thread.is_alive():
            errors.append("Hotkey-Listener konnte nicht gestartet werden")
        errors.extend(thread.errors)
        global _thread
        with _lock:
            _thread = thread

    for error in errors:
        log.warning("Hotkey %s", error)
    return errors


def stop() -> None:
    global _thread
    with _lock:
        thread = _thread
        _thread = None
    if thread is not None:
        thread.stop()
        thread.join(1.0)
