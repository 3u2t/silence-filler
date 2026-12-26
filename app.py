from __future__ import annotations

import argparse
import ctypes
import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from silence_filler import __version__, hotkeys
from silence_filler.config import LOG_PATH, Config
from silence_filler.filler import Filler

APP_ID = "3u2t.SilenceFiller"
SHOW_SETTINGS_EVENT = "Local\\SilenceFillerShowSettings"
QUIT_EVENT = "Local\\SilenceFillerQuit"
ENABLE_EVENT = "Local\\SilenceFillerEnable"
DISABLE_EVENT = "Local\\SilenceFillerDisable"
EVENT_MODIFY_STATE = 0x0002


def setup_logging(console: bool, debug: bool) -> None:
    level = logging.DEBUG if debug else logging.INFO
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    root = logging.getLogger()
    root.setLevel(level)

    # comtypes is extremely chatty on DEBUG and drowns out our own messages.
    logging.getLogger("comtypes").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root.addHandler(stream)


def enable_dpi_awareness() -> None:
    """Keep tray icon and settings window sharp on scaled displays."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def set_app_user_model_id() -> None:
    """Give the process a stable identity for the taskbar and notifications."""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
        shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def _create_event(name: str):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    return kernel32.CreateEventW(None, False, False, name)


def _signal_event(name: str) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p]
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return False
    try:
        kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        kernel32.SetEvent(handle)
    finally:
        kernel32.CloseHandle(handle)
    return True


def _wait_for_pid(pid: int, timeout_ms: int = 20000) -> None:
    """Wait for the previous instance to exit after an update restart."""
    if pid <= 0:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        if not handle:
            return
        try:
            kernel32.WaitForSingleObject(handle, int(timeout_ms))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass


def _quit_app(filler: Filler) -> None:
    try:
        from silence_filler.settings_ui import close_settings

        close_settings()
    except Exception:
        pass
    try:
        from silence_filler.tray import stop_tray

        stop_tray()
    except Exception:
        pass
    try:
        hotkeys.stop()
    except Exception:
        pass
    filler.stop()


def _watch_events(
    filler: Filler, show_event, quit_event, enable_event, disable_event
) -> None:
    """Listen for a second launch: show settings, toggle autofill or quit."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForMultipleObjects.restype = ctypes.c_uint
    kernel32.WaitForMultipleObjects.argtypes = [
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_bool,
        ctypes.c_uint,
    ]
    handles = (ctypes.c_void_p * 4)(show_event, quit_event, enable_event, disable_event)
    while not filler._stop.is_set():
        result = kernel32.WaitForMultipleObjects(4, handles, False, 500)
        if result == 0:
            try:
                from silence_filler.settings_ui import open_settings

                open_settings(filler)
            except Exception:
                logging.getLogger("silence-filler").exception(
                    "Could not open settings from the second launch"
                )
        elif result == 1:
            _quit_app(filler)
            return
        elif result == 2:
            filler.set_enabled(True)
        elif result == 3:
            filler.set_enabled(False)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Start music automatically when no other audio is playing."
    )
    parser.add_argument(
        "--no-tray", action="store_true", help="run in the console without a tray icon"
    )
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    parser.add_argument(
        "--background",
        action="store_true",
        help="start in the tray without opening the settings window",
    )
    parser.add_argument(
        "--settings", action="store_true", help="open the settings window after start"
    )
    parser.add_argument(
        "--quit", action="store_true", help="ask a running instance to quit"
    )
    toggle = parser.add_mutually_exclusive_group()
    toggle.add_argument(
        "--enable", action="store_true", help="turn autofill on in the running instance"
    )
    toggle.add_argument(
        "--disable", action="store_true", help="turn autofill off in the running instance"
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--wait-pid",
        type=int,
        default=0,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    set_app_user_model_id()
    setup_logging(console=args.no_tray or args.debug, debug=args.debug)
    enable_dpi_awareness()
    log = logging.getLogger("silence-filler")
    log.info("Starting Silence Filler %s", __version__)

    if args.wait_pid:
        log.info("Waiting for previous instance (PID %s) to exit", args.wait_pid)
        _wait_for_pid(args.wait_pid)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    mutex = kernel32.CreateMutexW(None, False, "Local\\SilenceFiller")
    already_running = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS

    if already_running:
        if args.quit:
            if _signal_event(QUIT_EVENT):
                log.info("Asked the running instance to quit")
            else:
                log.info("No running instance answered the quit request")
            return 0

        if args.enable:
            if _signal_event(ENABLE_EVENT):
                log.info("Asked the running instance to enable autofill")
            else:
                log.info("No running instance answered the enable request")
            return 0

        if args.disable:
            if _signal_event(DISABLE_EVENT):
                log.info("Asked the running instance to disable autofill")
            else:
                log.info("No running instance answered the disable request")
            return 0

        if args.background:
            log.info("Another instance is already running")
            return 0

        if args.settings:
            if _signal_event(SHOW_SETTINGS_EVENT):
                log.info("Asked the running instance to show its settings")
            else:
                # Very old build without the event listener.
                ctypes.windll.user32.MessageBoxW(
                    None, "Silence Filler läuft bereits.", "Silence Filler", 0x40
                )
            return 0

        # A normal launch (Start Menu, taskbar, ...) must stay quiet when the
        # tray app is already running. Settings live in the tray menu.
        log.info("Another instance is already running")
        return 0

    if args.quit:
        log.info("No running instance to quit")
        return 0

    cfg = Config.load()

    if getattr(sys, "frozen", False):
        try:
            from silence_filler.updater import cleanup_leftovers

            cleanup_leftovers(Path(sys.executable))
        except Exception:
            log.debug("Could not clean up update leftovers", exc_info=True)

    if args.enable or args.disable:
        cfg.enabled = bool(args.enable)
        try:
            cfg.save()
        except Exception:
            log.exception("Could not save the autofill state")
        if args.disable:
            log.info("Autofill disabled; no running instance")
            return 0
        # Nothing is running yet: start quietly in the tray, already enabled.
        args.background = True
        args.settings = False

    filler = Filler(cfg, log)

    show_event = _create_event(SHOW_SETTINGS_EVENT)
    quit_event = _create_event(QUIT_EVENT)
    enable_event = _create_event(ENABLE_EVENT)
    disable_event = _create_event(DISABLE_EVENT)
    if show_event and quit_event and enable_event and disable_event:
        threading.Thread(
            target=_watch_events,
            args=(filler, show_event, quit_event, enable_event, disable_event),
            name="instance-events",
            daemon=True,
        ).start()

    if args.no_tray:
        try:
            hotkeys.start(filler)
        except Exception:
            log.exception("Could not start the global hotkeys")
        try:
            filler.run()
        finally:
            hotkeys.stop()
        return 0

    try:
        from silence_filler.tray import run_tray
    except Exception as exc:
        log.warning("Tray icon not available (%s); running in console mode", exc)
        filler.run()
        return 0

    filler.start_in_thread()
    try:
        hotkeys.start(filler)
    except Exception:
        log.exception("Could not start the global hotkeys")

    update_manager = None
    try:
        from silence_filler.updater import UpdateManager

        update_manager = UpdateManager(
            cfg, log, request_quit=lambda: _quit_app(filler)
        )
        filler.updates = update_manager
        update_manager.start()
    except Exception:
        log.exception("Could not start the automatic update checker")

    # The settings window opens explicitly, or once on first-time setup. After
    # the settings have been saved, normal starts stay in the tray.
    show_settings = args.settings or (not args.background and not cfg.configured)
    if show_settings and not args.settings:
        log.info("First start: opening settings")
    try:
        run_tray(filler, show_settings=show_settings)
    except Exception:
        log.exception("Tray failed; shutting down")
        hotkeys.stop()
        filler.stop()
        filler.wait(2)
        return 1
    finally:
        if update_manager is not None:
            update_manager.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
