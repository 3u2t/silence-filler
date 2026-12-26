from __future__ import annotations

import copy
import ctypes
import logging
import os
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

import psutil

from . import __version__, updater
from .config import CONFIG_PATH, LOG_PATH, Config
from .hotkeys import parse_hotkey
from .players import (
    ALWAYS_EXEMPT_PROCESSES,
    AUTO,
    CLIENTS,
    client_for_path,
    find_installed_path,
    normalize_client,
)
from .shortcuts import is_autostart_enabled, set_autostart

log = logging.getLogger(__name__)

WINDOW_TITLE = "Silence Filler – Einstellungen"
WM_CLOSE = 0x0010
PLAYER_LABELS = {
    AUTO: "Automatisch (Spotify oder Rustify)",
    "spotify": "Spotify",
    "rustify": "Rustify",
}
PLAYER_VALUES = {label: value for value, label in PLAYER_LABELS.items()}

WINDOW_WIDTH = 580

# Dark palette, kept deliberately calm and low-contrast so the window does not
# glare at night. The green accent matches the tray icon.
BG = "#121613"
FIELD = "#191f1b"
FIELD_HOVER = "#1e2620"
BORDER = "#2a342e"
BORDER_STRONG = "#3b4940"
TEXT = "#e8efe9"
MUTED = "#8a998f"
ACCENT = "#33c476"
ACCENT_HOVER = "#48d68c"
ACCENT_PRESSED = "#269f5e"
ACCENT_TEXT = "#06140c"
TREE_BG = "#151b17"

FONT = ("Segoe UI", 10)
FONT_LABEL = ("Segoe UI", 11)
FONT_HINT = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_SECTION = ("Segoe UI", 8, "bold")

_lock = threading.Lock()
_thread: threading.Thread | None = None
_user32 = None


# --------------------------------------------------------------------- helpers


def _get_user32():
    global _user32
    if _user32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        _user32 = user32
    return _user32


def _apply_dark_titlebar(window: tk.Misc) -> None:
    """Ask DWM to draw the title bar dark (Windows 10 2004+ / Windows 11)."""
    try:
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetParent.argtypes = [ctypes.c_void_p]
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        value = ctypes.c_int(1)
        for attribute in (20, 19):
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attribute),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if result == 0:
                break
    except Exception:
        pass


def _format_number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def _parse_number(text: str) -> float:
    cleaned = (text or "").strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        raise ValueError("leer")
    return float(cleaned)


def _running_process_names(taken: set[str]) -> list[str]:
    names: set[str] = set()
    reserved = set(ALWAYS_EXEMPT_PROCESSES)
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").strip().lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name and name not in taken and name not in reserved:
            names.add(name)
    return sorted(names)


# ------------------------------------------------------------------ public API


def open_settings(filler) -> None:
    """Open the settings window, or bring the existing one to the front."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            _focus_window()
            return
        _thread = threading.Thread(
            target=_run_window, args=(filler,), name="settings-window", daemon=True
        )
        _thread.start()


def close_settings() -> None:
    hwnd = _get_user32().FindWindowW(None, WINDOW_TITLE)
    if hwnd:
        _get_user32().PostMessageW(hwnd, WM_CLOSE, 0, 0)


def _focus_window() -> None:
    user32 = _get_user32()
    hwnd = user32.FindWindowW(None, WINDOW_TITLE)
    if hwnd:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def _run_window(filler) -> None:
    try:
        window = SettingsWindow(filler)
    except Exception:
        log.exception("Could not build the settings window")
        return
    try:
        window.root.mainloop()
    except Exception:
        log.exception("Settings window crashed")
    finally:
        try:
            window.root.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------- window


class SettingsWindow:
    def __init__(self, filler):
        self.filler = filler
        self.cfg = filler.cfg

        self.root = tk.Tk()
        self.root.title(WINDOW_TITLE)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)
        self.root.bind("<Escape>", lambda _event: self._cancel())
        self.root.bind("<Return>", lambda _event: self._save())
        self.root.option_add("*TCombobox*Listbox.background", FIELD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", ACCENT_TEXT)
        self.root.option_add("*TCombobox*Listbox.borderWidth", 0)

        self._icon_image = None
        self._logo_image = None
        self._check_images: dict[str, object] = {}
        self._set_window_icon()

        self._page_key = "simple"
        self._status_dot = None
        self._poll_job = None
        self._update_busy = False
        self._update_queue: queue.Queue = queue.Queue()
        self._update_jobs: set = set()
        self.var_status = tk.StringVar(value=getattr(self.filler, "status", "–"))

        self._init_variables()
        self._setup_style()
        self._build()
        self._show_page("simple", reposition=True)
        self._flash()
        self._poll_status()
        self.root.after(20, lambda: _apply_dark_titlebar(self.root))

    def _init_variables(self) -> None:
        self.var_silence = tk.StringVar(
            value=_format_number(self.cfg.silence_delay_seconds, 1)
        )
        self.var_pause = tk.StringVar(
            value=_format_number(self.cfg.pause_delay_seconds, 1)
        )
        self.var_launch = tk.BooleanVar(value=self.cfg.launch_spotify_if_closed)
        self.var_minimized = tk.BooleanVar(value=self.cfg.start_minimized)
        self.var_start_playing = tk.BooleanVar(value=self.cfg.start_playing_on_launch)
        self.var_fade = tk.BooleanVar(value=self.cfg.fade_in_enabled)
        self.var_fade_seconds = tk.StringVar(
            value=_format_number(self.cfg.fade_in_seconds, 1)
        )
        self.var_mic = tk.BooleanVar(value=self.cfg.pause_on_microphone)
        self.var_hotkey_enable = tk.StringVar(value=self.cfg.hotkey_enable)
        self.var_hotkey_disable = tk.StringVar(value=self.cfg.hotkey_disable)
        self.var_system_sounds = tk.BooleanVar(value=self.cfg.ignore_system_sounds)
        self.var_threshold = tk.StringVar(
            value=_format_number(self.cfg.audio_threshold, 4)
        )
        self.var_poll = tk.StringVar(
            value=_format_number(self.cfg.poll_interval_seconds, 2)
        )
        self.var_player = tk.StringVar(
            value=PLAYER_LABELS[normalize_client(self.cfg.player)]
        )
        self.var_spotify_path = tk.StringVar(value=self.cfg.spotify_path)
        self.var_auto_update = tk.BooleanVar(value=self.cfg.auto_update_enabled)
        self.var_update_status = tk.StringVar(value=f"Version {__version__}")
        try:
            autostart = is_autostart_enabled()
        except Exception:
            autostart = False
        self.var_autostart = tk.BooleanVar(value=autostart)

    def _set_window_icon(self) -> None:
        try:
            from PIL import ImageTk

            from .icon import make_icon

            self._icon_image = ImageTk.PhotoImage(make_icon(True, False))
            self._logo_image = ImageTk.PhotoImage(make_icon(True, False, 40))
            self.root.iconphoto(True, self._icon_image)
        except Exception:
            log.debug("Could not set the window icon", exc_info=True)

    # ------------------------------------------------------------------ style

    def _make_check_images(self) -> None:
        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:
            return
        scale = 4
        size = 18

        def make(checked: bool, disabled: bool = False) -> object:
            image = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            box = (scale, scale, (size - 1) * scale, (size - 1) * scale)
            if checked:
                fill = "#2b5c40" if disabled else ACCENT
                draw.rounded_rectangle(box, radius=4 * scale, fill=fill)
                color = "#1a3324" if disabled else ACCENT_TEXT
                points = [
                    (4.6 * scale, 9.2 * scale),
                    (7.7 * scale, 12.2 * scale),
                    (13.5 * scale, 5.8 * scale),
                ]
                draw.line(points, fill=color, width=2 * scale, joint="curve")
            else:
                outline = "#2a352e" if disabled else BORDER_STRONG
                fill = "#141916" if disabled else FIELD
                draw.rounded_rectangle(
                    box, radius=4 * scale, fill=fill, outline=outline, width=scale
                )
            return ImageTk.PhotoImage(image.resize((size, size), Image.LANCZOS))

        self._check_images = {
            "off": make(False),
            "on": make(True),
            "off_disabled": make(False, True),
            "on_disabled": make(True, True),
        }

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family="Segoe UI", size=10)
            except tk.TclError:
                pass

        self._make_check_images()
        if len(self._check_images) == 4:
            style.element_create(
                "Dark.Checkbutton.indicator",
                "image",
                self._check_images["off"],
                ("disabled", self._check_images["off_disabled"]),
                ("selected", self._check_images["on"]),
                ("disabled", "selected", self._check_images["on_disabled"]),
            )
            style.layout(
                "TCheckbutton",
                [
                    (
                        "Checkbutton.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                (
                                    "Dark.Checkbutton.indicator",
                                    {"side": "left", "sticky": ""},
                                ),
                                (
                                    "Checkbutton.focus",
                                    {
                                        "side": "left",
                                        "sticky": "w",
                                        "children": [
                                            ("Checkbutton.label", {"sticky": "nswe"})
                                        ],
                                    },
                                ),
                            ],
                        },
                    )
                ],
            )

        style.configure(
            ".",
            background=BG,
            foreground=TEXT,
            font=FONT,
            focuscolor=BG,
            bordercolor=BORDER,
        )
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT, font=FONT)

        style.configure(
            "TCheckbutton",
            background=BG,
            foreground=TEXT,
            font=FONT,
            padding=(0, 5),
            indicatorcolor=BG,
        )
        style.map(
            "TCheckbutton",
            background=[("active", BG)],
            foreground=[("disabled", "#5e6d63")],
        )
        style.configure(
            "Large.TCheckbutton",
            background=BG,
            foreground=TEXT,
            font=("Segoe UI", 11),
            padding=(0, 8),
        )
        style.map(
            "Large.TCheckbutton",
            background=[("active", BG)],
            foreground=[("disabled", "#5e6d63")],
        )

        style.configure(
            "TButton",
            background="#1f2822",
            foreground=TEXT,
            bordercolor=BORDER,
            lightcolor="#1f2822",
            darkcolor="#1f2822",
            focuscolor=BG,
            padding=(14, 6),
            font=FONT,
        )
        style.map(
            "TButton",
            background=[
                ("disabled", "#171c19"),
                ("pressed", "#141916"),
                ("active", "#28342c"),
            ],
            foreground=[("disabled", "#5e6d63")],
            bordercolor=[("focus", ACCENT), ("active", BORDER_STRONG)],
        )

        style.configure(
            "Accent.TButton",
            background=ACCENT,
            foreground=ACCENT_TEXT,
            bordercolor=ACCENT,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            focuscolor=BG,
            padding=(18, 6),
            font=("Segoe UI", 10, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[
                ("disabled", "#2b5c40"),
                ("pressed", ACCENT_PRESSED),
                ("active", ACCENT_HOVER),
            ],
            foreground=[("disabled", "#7fa58d")],
            bordercolor=[("active", ACCENT_HOVER), ("pressed", ACCENT_PRESSED)],
        )

        style.configure(
            "Ghost.TButton",
            background=BG,
            foreground=MUTED,
            bordercolor=BG,
            lightcolor=BG,
            darkcolor=BG,
            focuscolor=BG,
            padding=(8, 6),
            font=FONT_HINT,
        )
        style.map(
            "Ghost.TButton",
            background=[("pressed", "#1a221d"), ("active", "#1d2620")],
            foreground=[("active", TEXT)],
            bordercolor=[("active", "#1d2620"), ("pressed", "#1a221d")],
        )

        style.configure(
            "Link.TButton",
            background=BG,
            foreground=MUTED,
            bordercolor=BG,
            lightcolor=BG,
            darkcolor=BG,
            focuscolor=BG,
            padding=(6, 5),
            font=FONT_HINT,
        )
        style.map(
            "Link.TButton",
            background=[("pressed", "#1a221d"), ("active", "#1d2620")],
            foreground=[("active", TEXT)],
            bordercolor=[("active", "#1d2620"), ("pressed", "#1a221d")],
        )

        style.configure(
            "TEntry",
            fieldbackground=FIELD,
            foreground=TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            insertcolor=TEXT,
            padding=(8, 6),
        )
        style.map(
            "TEntry",
            bordercolor=[("focus", ACCENT)],
            lightcolor=[("focus", ACCENT)],
            darkcolor=[("focus", ACCENT)],
        )

        style.configure(
            "TCombobox",
            fieldbackground=FIELD,
            background=FIELD,
            foreground=TEXT,
            arrowcolor=MUTED,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=(8, 6),
            arrowsize=12,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", FIELD), ("disabled", "#171c19")],
            foreground=[("readonly", TEXT), ("disabled", "#5e6d63")],
            background=[("readonly", FIELD), ("active", FIELD_HOVER)],
            selectbackground=[("readonly", FIELD)],
            selectforeground=[("readonly", TEXT)],
            bordercolor=[("focus", ACCENT)],
            arrowcolor=[("disabled", "#4b5850")],
        )

        style.configure(
            "TSpinbox",
            fieldbackground=FIELD,
            background=FIELD,
            foreground=TEXT,
            arrowcolor=MUTED,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=(8, 5),
            arrowsize=12,
        )
        style.map(
            "TSpinbox",
            fieldbackground=[("disabled", "#151a17")],
            foreground=[("disabled", "#5e6d63")],
            arrowcolor=[("disabled", "#3a4640")],
            bordercolor=[("focus", ACCENT)],
        )

        style.configure(
            "Treeview",
            background=TREE_BG,
            fieldbackground=TREE_BG,
            foreground=TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            relief="flat",
            rowheight=29,
            font=FONT,
        )
        style.map(
            "Treeview",
            background=[("selected", "#245037")],
            foreground=[("selected", "#f4fbf6")],
        )
        style.configure(
            "Treeview.Heading",
            background="#1c241f",
            foreground=MUTED,
            bordercolor=BORDER,
            lightcolor="#1c241f",
            darkcolor="#1c241f",
            relief="flat",
            font=FONT_SECTION,
            padding=(10, 7),
        )
        style.map("Treeview.Heading", background=[("active", "#232d27")])

        try:
            style.layout(
                "Vertical.TScrollbar",
                [
                    (
                        "Vertical.TScrollbar.trough",
                        {
                            "sticky": "ns",
                            "children": [
                                (
                                    "Vertical.TScrollbar.thumb",
                                    {"expand": "1", "sticky": "nswe"},
                                )
                            ],
                        },
                    )
                ],
            )
        except tk.TclError:
            pass
        style.configure(
            "Vertical.TScrollbar",
            background="#44564b",
            troughcolor="#191f1b",
            bordercolor="#191f1b",
            lightcolor="#44564b",
            darkcolor="#44564b",
            arrowcolor=MUTED,
            gripcount=0,
            arrowsize=11,
        )
        style.map(
            "Vertical.TScrollbar",
            background=[("active", "#5c7264")],
            arrowcolor=[("active", TEXT)],
        )

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        main = tk.Frame(self.root, bg=BG)
        main.pack(fill="both", expand=True, padx=24, pady=(18, 16))

        header = tk.Frame(main, bg=BG)
        header.pack(fill="x")
        brand = tk.Frame(header, bg=BG)
        brand.pack(side="left")
        if self._logo_image is not None:
            tk.Label(brand, image=self._logo_image, bg=BG, bd=0).pack(
                side="left", padx=(0, 10)
            )
        brand_text = tk.Frame(brand, bg=BG)
        brand_text.pack(side="left")
        tk.Label(
            brand_text,
            text="Silence Filler",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            brand_text,
            text=f"Musik bei Stille · v{__version__}",
            bg=BG,
            fg=MUTED,
            font=FONT_HINT,
        ).pack(anchor="w")

        status = tk.Frame(header, bg=BG)
        status.pack(side="right", anchor="n")
        dot = tk.Canvas(
            status, width=10, height=10, bg=BG, highlightthickness=0, bd=0
        )
        dot.pack(side="left", anchor="n", pady=(7, 0))
        dot.create_oval(1, 1, 9, 9, fill="#7f9a8b", outline="", tags="dot")
        self._status_dot = dot
        tk.Label(
            status,
            textvariable=self.var_status,
            bg=BG,
            fg=MUTED,
            font=FONT,
            wraplength=205,
            justify="right",
            anchor="e",
        ).pack(side="left", padx=(7, 0))

        footer = tk.Frame(main, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(14, 0))
        ttk.Button(
            footer,
            text="Standardwerte",
            style="Ghost.TButton",
            command=self._reset_defaults,
        ).pack(side="left")
        ttk.Button(
            footer,
            text="Speichern",
            style="Accent.TButton",
            command=self._save,
        ).pack(side="right")
        ttk.Button(footer, text="Abbrechen", command=self._cancel).pack(
            side="right", padx=(0, 8)
        )

        tk.Frame(main, bg=BORDER, height=1).pack(side="bottom", fill="x", pady=(12, 0))

        self.view = tk.Frame(main, bg=BG)
        self.view.pack(fill="both", expand=True, pady=(14, 0))

        self._simple_page = tk.Frame(self.view, bg=BG)
        self._advanced_page = tk.Frame(self.view, bg=BG)
        self._build_simple_page(self._simple_page)
        self._build_advanced_page(self._advanced_page)

    def _build_simple_page(self, page: tk.Frame) -> None:
        form = tk.Frame(page, bg=BG)
        form.pack(fill="x")
        form.columnconfigure(0, weight=1)

        def timing_row(
            row: int,
            text: str,
            variable: tk.StringVar,
            low: float,
            high: float,
            step: float,
            decimals: int,
        ) -> None:
            tk.Label(
                form, text=text, bg=BG, fg=TEXT, font=FONT_LABEL
            ).grid(row=row, column=0, sticky="w", pady=6)
            box = tk.Frame(form, bg=BG)
            box.grid(row=row, column=1, sticky="e", pady=6)
            self._spin(box, variable, low, high, step, decimals, width=7).pack(
                side="left"
            )
            tk.Label(box, text="Sek.", bg=BG, fg=MUTED, font=FONT_HINT).pack(
                side="left", padx=(7, 0)
            )

        timing_row(0, "Stille bis Musik startet", self.var_silence, 0.5, 600.0, 0.5, 1)
        timing_row(1, "Pause bei anderem Ton", self.var_pause, 0.2, 30.0, 0.1, 1)

        tk.Frame(page, bg=BORDER, height=1).pack(fill="x", pady=(14, 12))

        toggles = tk.Frame(page, bg=BG)
        toggles.pack(fill="x")
        self.chk_mic = ttk.Checkbutton(
            toggles,
            text="Während Anrufen pausiert bleiben",
            variable=self.var_mic,
            style="Large.TCheckbutton",
        )
        self.chk_mic.pack(anchor="w")
        self.chk_fade = ttk.Checkbutton(
            toggles,
            text="Musik langsam einblenden",
            variable=self.var_fade,
            command=self._sync_fade,
            style="Large.TCheckbutton",
        )
        self.chk_fade.pack(anchor="w")

        more = tk.Button(
            page,
            text="Weitere Einstellungen  →",
            command=lambda: self._show_page("advanced"),
            bg=BG,
            fg=ACCENT,
            activebackground=BG,
            activeforeground=ACCENT_HOVER,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=("Segoe UI", 10, "bold"),
            padx=0,
            pady=0,
            anchor="w",
        )
        more.pack(anchor="w", pady=(18, 4))
        more.bind("<Enter>", lambda _e: more.configure(fg=ACCENT_HOVER))
        more.bind("<Leave>", lambda _e: more.configure(fg=ACCENT))

    # --------------------------------------------------------- advanced page

    def _build_advanced_page(self, page: tk.Frame) -> None:
        top = tk.Frame(page, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        back = tk.Button(
            top,
            text="←  Zurück",
            command=lambda: self._show_page("simple"),
            bg=BG,
            fg=ACCENT,
            activebackground=BG,
            activeforeground=ACCENT_HOVER,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=FONT_BOLD,
            padx=0,
            pady=0,
        )
        back.pack(side="left")
        tk.Label(
            top, text="Weitere Einstellungen", bg=BG, fg=TEXT, font=FONT_BOLD
        ).pack(side="left", padx=(14, 0))

        wrap = tk.Frame(page, bg=BG)
        wrap.pack(fill="both", expand=True, pady=(6, 0))
        self._adv_canvas = tk.Canvas(
            wrap, bg=BG, highlightthickness=0, bd=0, yscrollincrement=24
        )
        scroll = ttk.Scrollbar(
            wrap, orient="vertical", command=self._adv_canvas.yview
        )
        self._adv_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(6, 0))
        self._adv_canvas.pack(side="left", fill="both", expand=True)

        inner = tk.Frame(self._adv_canvas, bg=BG)
        inner.pack(fill="both", expand=True)
        self._adv_inner = inner
        window_id = self._adv_canvas.create_window(
            (0, 0), window=inner, anchor="nw"
        )
        inner.bind(
            "<Configure>",
            lambda _e: self._adv_canvas.configure(
                scrollregion=self._adv_canvas.bbox("all")
            ),
        )
        self._adv_canvas.bind(
            "<Configure>",
            lambda event: self._adv_canvas.itemconfigure(window_id, width=event.width),
        )
        self.root.bind("<MouseWheel>", self._on_mousewheel)

        self._build_playback_section(inner)
        self._build_hotkeys_section(inner)
        self._build_exceptions_section(inner)
        self._build_audio_section(inner)
        self._build_system_section(inner)
        self._build_tools_section(inner)

    def _section(self, parent: tk.Frame, title: str) -> tk.Frame:
        first = not getattr(self, "_first_section_done", False)
        self._first_section_done = True
        if not first:
            tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", pady=(16, 0))
        tk.Label(
            parent,
            text=title.upper(),
            bg=BG,
            fg=ACCENT,
            font=FONT_SECTION,
            anchor="w",
        ).pack(fill="x", pady=(0 if first else 13, 7))
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="x", padx=(2, 4))
        return body

    def _field_frame(self, parent: tk.Frame) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG)
        frame.pack(fill="x", pady=(8, 0))
        frame.columnconfigure(1, weight=1)
        return frame

    def _build_playback_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Wiedergabe")
        self.chk_launch = ttk.Checkbutton(
            body,
            text="Musik starten, wenn der Client geschlossen ist",
            variable=self.var_launch,
            command=self._sync_minimized,
        )
        self.chk_launch.pack(anchor="w")
        self.chk_minimized = ttk.Checkbutton(
            body,
            text="Musik-Client dabei minimiert öffnen",
            variable=self.var_minimized,
        )
        self.chk_minimized.pack(anchor="w", padx=(26, 0))
        self.chk_start_playing = ttk.Checkbutton(
            body,
            text="Beim Start der App sofort abspielen, wenn es still ist",
            variable=self.var_start_playing,
        )
        self.chk_start_playing.pack(anchor="w", pady=(4, 0))

        row = self._field_frame(body)
        tk.Label(row, text="Musik-Client", bg=BG, fg=TEXT, font=FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 14)
        )
        self.cmb_player = ttk.Combobox(
            row,
            textvariable=self.var_player,
            values=list(PLAYER_LABELS.values()),
            state="readonly",
            width=34,
        )
        self.cmb_player.grid(row=0, column=1, sticky="w")
        self.cmb_player.bind("<<ComboboxSelected>>", self._on_player_changed)

        row = self._field_frame(body)
        tk.Label(row, text="Musik-Programm", bg=BG, fg=TEXT, font=FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 14)
        )
        path_box = tk.Frame(row, bg=BG)
        path_box.grid(row=0, column=1, sticky="ew")
        path_box.columnconfigure(0, weight=1)
        ttk.Entry(path_box, textvariable=self.var_spotify_path).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(
            path_box, text="Durchsuchen …", command=self._browse_spotify
        ).grid(row=0, column=1, padx=(8, 0))

        row = self._field_frame(body)
        tk.Label(row, text="Einblenddauer", bg=BG, fg=TEXT, font=FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 14)
        )
        fade_box = tk.Frame(row, bg=BG)
        fade_box.grid(row=0, column=1, sticky="w")
        self.spin_fade = self._spin(
            fade_box, self.var_fade_seconds, 0.5, 30.0, 0.5, 1
        )
        self.spin_fade.pack(side="left")
        tk.Label(fade_box, text="Sek.", bg=BG, fg=MUTED, font=FONT_HINT).pack(
            side="left", padx=(7, 0)
        )
        self._sync_minimized()
        self._sync_fade()

    def _build_hotkeys_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Tastenkürzel")
        row = self._field_frame(body)
        tk.Label(row, text="Autofill aktivieren", bg=BG, fg=TEXT, font=FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 14)
        )
        ttk.Entry(row, textvariable=self.var_hotkey_enable, width=28).grid(
            row=0, column=1, sticky="w"
        )

        row = self._field_frame(body)
        tk.Label(row, text="Autofill deaktivieren", bg=BG, fg=TEXT, font=FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 14)
        )
        ttk.Entry(row, textvariable=self.var_hotkey_disable, width=28).grid(
            row=0, column=1, sticky="w"
        )
        tk.Label(
            body,
            text="z. B. ctrl+alt+shift+a  ·  leer lassen schaltet das Kürzel aus",
            bg=BG,
            fg=MUTED,
            font=FONT_HINT,
            anchor="w",
        ).pack(fill="x", pady=(7, 0))

    def _build_exceptions_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Ausnahmen")
        tk.Label(
            body,
            text="Diese Apps pausieren die Musik nicht – Ton und Mikrofon zählen beide.",
            bg=BG,
            fg=MUTED,
            font=FONT_HINT,
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(0, 7))

        tree_frame = tk.Frame(
            body, bg=BG, highlightbackground=BORDER, highlightthickness=1
        )
        tree_frame.pack(fill="x")
        always_exempt = set(ALWAYS_EXEMPT_PROCESSES)
        exceptions = [
            p for p in self.cfg.exception_processes if p.lower() not in always_exempt
        ]
        self.tree_exceptions = ttk.Treeview(
            tree_frame,
            columns=("name",),
            show="headings",
            height=6,
            selectmode="extended",
        )
        self.tree_exceptions.heading("name", text="Programm", anchor="w")
        self.tree_exceptions.column("name", width=470, anchor="w")
        scroll = ttk.Scrollbar(
            tree_frame, orient="vertical", command=self.tree_exceptions.yview
        )
        self.tree_exceptions.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree_exceptions.pack(side="left", fill="x", expand=True)
        for value in exceptions:
            self.tree_exceptions.insert("", "end", values=(value,))

        buttons = tk.Frame(body, bg=BG)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(
            buttons,
            text="Hinzufügen …",
            command=lambda: self._add_process(self.tree_exceptions),
        ).pack(side="left")
        ttk.Button(
            buttons,
            text="Entfernen",
            command=lambda: self._remove_process(self.tree_exceptions),
        ).pack(side="left", padx=(8, 0))

        self.chk_system_sounds = ttk.Checkbutton(
            body,
            text="Windows-Systemtöne ignorieren",
            variable=self.var_system_sounds,
        )
        self.chk_system_sounds.pack(anchor="w", pady=(10, 0))

    def _build_audio_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Audio")
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x")
        row.columnconfigure(0, weight=1, uniform="audio")
        row.columnconfigure(1, weight=1, uniform="audio")

        col = tk.Frame(row, bg=BG)
        col.grid(row=0, column=0, sticky="w")
        tk.Label(col, text="Pegel-Schwelle", bg=BG, fg=TEXT, font=FONT).pack(
            anchor="w"
        )
        self._spin(col, self.var_threshold, 0.0001, 0.5, 0.0005, 4).pack(
            anchor="w", pady=(6, 0)
        )

        col = tk.Frame(row, bg=BG)
        col.grid(row=0, column=1, sticky="w")
        tk.Label(col, text="Abtastrate", bg=BG, fg=TEXT, font=FONT).pack(anchor="w")
        box = tk.Frame(col, bg=BG)
        box.pack(anchor="w", pady=(6, 0))
        self._spin(box, self.var_poll, 0.1, 2.0, 0.05, 2).pack(side="left")
        tk.Label(box, text="Sek.", bg=BG, fg=MUTED, font=FONT_HINT).pack(
            side="left", padx=(7, 0)
        )

    def _build_system_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "System & Updates")
        self.chk_autostart = ttk.Checkbutton(
            body,
            text="Beim Anmelden automatisch starten",
            variable=self.var_autostart,
        )
        self.chk_autostart.pack(anchor="w")
        self.chk_auto_update = ttk.Checkbutton(
            body,
            text="Automatisch nach Updates suchen und installieren",
            variable=self.var_auto_update,
        )
        self.chk_auto_update.pack(anchor="w", pady=(3, 0))

        update_row = tk.Frame(body, bg=BG)
        update_row.pack(fill="x", pady=(8, 0))
        self.btn_check_updates = ttk.Button(
            update_row, text="Jetzt nach Updates suchen", command=self._check_updates
        )
        self.btn_check_updates.pack(side="left")
        tk.Label(
            update_row,
            textvariable=self.var_update_status,
            bg=BG,
            fg=MUTED,
            font=FONT_HINT,
            anchor="w",
            justify="left",
            wraplength=260,
        ).pack(side="left", padx=(12, 0))

    def _build_tools_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Werkzeuge")
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x")
        ttk.Button(
            row,
            text="Musik starten",
            command=lambda: self._call_filler("manual_play"),
        ).pack(side="left")
        ttk.Button(
            row,
            text="Musik pausieren",
            command=lambda: self._call_filler("manual_pause"),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="Log öffnen", command=self._open_log).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(
            row,
            text="config.json öffnen",
            style="Link.TButton",
            command=self._open_config,
        ).pack(side="right")

    # --------------------------------------------------------------- view switch

    def _show_page(self, key: str, reposition: bool = False) -> None:
        if key not in ("simple", "advanced"):
            return
        self._page_key = key
        if key == "simple":
            self._advanced_page.pack_forget()
            self._simple_page.pack(fill="both", expand=True)
        else:
            self._simple_page.pack_forget()
            self._advanced_page.pack(fill="both", expand=True)
        self._apply_geometry(key, reposition=reposition)

    def _apply_geometry(self, key: str, reposition: bool = False) -> None:
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = max(WINDOW_WIDTH, self.root.winfo_reqwidth())
        if key == "advanced":
            height = min(680, max(540, screen_h - 170))
        else:
            height = self.root.winfo_reqheight()
        if not reposition and self.root.winfo_viewable():
            x = self.root.winfo_x()
            y = self.root.winfo_y()
        else:
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 2 - 30)
        y = min(y, max(0, screen_h - height - 60))
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _on_mousewheel(self, event) -> None:
        if self._page_key != "advanced":
            return
        try:
            steps = int(-event.delta / 120)
            if steps:
                self._adv_canvas.yview_scroll(steps, "units")
        except tk.TclError:
            pass

    def _poll_status(self) -> None:
        try:
            status = getattr(self.filler, "status", "–")
            self.var_status.set(status)
            if self._status_dot is not None:
                enabled = bool(getattr(self.filler, "enabled", True))
                if not enabled or status == "Deaktiviert":
                    color = "#6f8277"
                elif status == "Musik läuft" or getattr(
                    self.filler, "_auto_active", False
                ):
                    color = ACCENT
                elif "Mikrofon" in status or status.startswith("Audio:"):
                    color = "#e5ad45"
                else:
                    color = "#7fb397"
                self._status_dot.itemconfigure("dot", fill=color)
            self._poll_job = self.root.after(1000, self._poll_status)
        except tk.TclError:
            pass

    # ----------------------------------------------------------------- updates

    def _check_updates(self) -> None:
        if self._update_busy:
            return
        self._update_busy = True
        self.var_update_status.set("Suche nach Updates …")
        self.btn_check_updates.state(["disabled"])
        manager = getattr(self.filler, "updates", None)

        def worker() -> None:
            try:
                if manager is not None:
                    info = manager.check()
                else:
                    info = updater.check_for_update(__version__)
                self._update_queue.put(("checked", info))
            except Exception as exc:
                self._update_queue.put(("error", str(exc)))

        threading.Thread(
            target=worker, name="manual-update-check", daemon=True
        ).start()
        self._poll_update_queue()

    def _poll_update_queue(self) -> None:
        try:
            while True:
                kind, payload = self._update_queue.get_nowait()
                self._handle_update_event(kind, payload)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if self._update_busy:
            try:
                job = self.root.after(100, self._poll_update_queue)
                self._update_jobs.add(job)
            except tk.TclError:
                pass

    def _finish_update_action(self, status: str) -> None:
        self._update_busy = False
        try:
            self.var_update_status.set(status)
            self.btn_check_updates.state(["!disabled"])
        except tk.TclError:
            pass

    def _handle_update_event(self, kind: str, payload) -> None:
        if kind == "error":
            self._finish_update_action("Update-Suche fehlgeschlagen.")
            messagebox.showerror("Updates", str(payload), parent=self.root)
            return

        if kind == "checked":
            info = payload
            if info is None:
                self._finish_update_action(f"Version {__version__} ist aktuell.")
                messagebox.showinfo(
                    "Updates",
                    f"Silence Filler {__version__} ist aktuell.",
                    parent=self.root,
                )
                return
            self.var_update_status.set(f"Update {info.version} verfügbar.")
            install = messagebox.askyesno(
                "Update verfügbar",
                f"Version {info.version} ist verfügbar "
                f"(installiert: {__version__}).\n\n"
                "Jetzt herunterladen und installieren?",
                parent=self.root,
            )
            if not install:
                self._finish_update_action(f"Update {info.version} verfügbar.")
                return
            manager = getattr(self.filler, "updates", None)
            if manager is None or manager.installed_exe() is None:
                self._finish_update_action(f"Update {info.version} verfügbar.")
                messagebox.showinfo(
                    "Updates",
                    f"Version {info.version} ist verfügbar.\n\n"
                    "Automatische Installation gibt es nur in der installierten "
                    "App; im Quellcode-Build bitte mit build.ps1 neu bauen.",
                    parent=self.root,
                )
                return
            self.var_update_status.set(f"Lade Update {info.version} …")

            def installer() -> None:
                try:
                    manager.install(info)
                    self._update_queue.put(("installed", info))
                except Exception as exc:
                    self._update_queue.put(("install_error", str(exc)))

            threading.Thread(
                target=installer, name="manual-update-install", daemon=True
            ).start()
            return

        if kind == "installed":
            info = payload
            self._finish_update_action(f"Update {info.version} installiert.")
            manager = getattr(self.filler, "updates", None)
            messagebox.showinfo(
                "Update installiert",
                f"Silence Filler {info.version} wurde installiert.\n"
                "Die App wird jetzt neu gestartet.",
                parent=self.root,
            )
            if manager is not None:
                manager.restart()
            return

        if kind == "install_error":
            self._finish_update_action("Update fehlgeschlagen.")
            messagebox.showerror("Update fehlgeschlagen", str(payload), parent=self.root)

    # ----------------------------------------------------------------- actions

    def _call_filler(self, name: str) -> None:
        action = getattr(self.filler, name, None)
        if callable(action):
            action()

    def _open_log(self) -> None:
        try:
            os.startfile(LOG_PATH)
        except Exception as exc:
            messagebox.showerror("Konnte nicht öffnen", str(exc), parent=self.root)

    def _spin(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        low: float,
        high: float,
        step: float,
        decimals: int,
        width: int = 9,
    ) -> ttk.Spinbox:
        spin = ttk.Spinbox(
            parent,
            from_=low,
            to=high,
            increment=step,
            width=width,
            textvariable=variable,
        )

        def normalize(*_args) -> None:
            try:
                value = _parse_number(variable.get())
            except ValueError:
                return
            variable.set(_format_number(value, decimals))

        spin.configure(command=normalize)
        spin.bind("<FocusOut>", normalize)
        return spin

    def _sync_minimized(self) -> None:
        if self.var_launch.get():
            self.chk_minimized.state(["!disabled"])
        else:
            self.chk_minimized.state(["disabled"])

    def _sync_fade(self) -> None:
        if self.var_fade.get():
            self.spin_fade.state(["!disabled"])
        else:
            self.spin_fade.state(["disabled"])

    def _add_process(self, tree: ttk.Treeview) -> None:
        taken = {
            str(tree.item(item, "values")[0]).lower() for item in tree.get_children()
        }
        dialog = _ProcessDialog(self.root, "Programm hinzufügen", taken)
        self.root.wait_window(dialog)
        if dialog.result:
            tree.insert("", "end", values=(dialog.result,))

    def _remove_process(self, tree: ttk.Treeview) -> None:
        for item in tree.selection():
            tree.delete(item)

    def _on_player_changed(self, _event=None) -> None:
        client = PLAYER_VALUES.get(self.var_player.get(), AUTO)
        if client not in CLIENTS:
            return
        current = self.var_spotify_path.get().strip()
        if client_for_path(current) != client:
            detected = find_installed_path(client)
            self.var_spotify_path.set(str(detected) if detected is not None else "")

    def _browse_spotify(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root,
            title="Spotify.exe oder Rustify.exe auswählen",
            filetypes=[("Programm", "*.exe"), ("Alle Dateien", "*.*")],
        )
        if path:
            self.var_spotify_path.set(path)
            client = client_for_path(path)
            if client in CLIENTS:
                self.var_player.set(PLAYER_LABELS[client])

    def _open_config(self) -> None:
        try:
            os.startfile(CONFIG_PATH)
        except Exception as exc:
            messagebox.showerror("Konnte nicht öffnen", str(exc), parent=self.root)

    # -------------------------------------------------------------------- data

    @staticmethod
    def _tree_values(tree: ttk.Treeview) -> list[str]:
        values = []
        for item in tree.get_children():
            name = str(tree.item(item, "values")[0]).strip().lower()
            if name and name not in values:
                values.append(name)
        return values

    def _read_number(
        self,
        variable: tk.StringVar,
        label: str,
        low: float,
        high: float,
        decimals: int,
    ) -> float:
        try:
            value = _parse_number(variable.get())
        except ValueError:
            raise ValueError(f"„{label}“ ist keine gültige Zahl.") from None
        if not low <= value <= high:
            raise ValueError(
                f"„{label}“ muss zwischen {_format_number(low, decimals)} und "
                f"{_format_number(high, decimals)} liegen."
            )
        return value

    def _collect(self) -> Config:
        new = copy.deepcopy(self.cfg)
        new.silence_delay_seconds = self._read_number(
            self.var_silence, "Stille-Verzögerung", 0.5, 600.0, 1
        )
        new.pause_delay_seconds = self._read_number(
            self.var_pause, "Pause-Verzögerung", 0.2, 30.0, 1
        )
        new.audio_threshold = self._read_number(
            self.var_threshold, "Pegel-Schwelle", 0.0001, 0.5, 4
        )
        new.poll_interval_seconds = self._read_number(
            self.var_poll, "Abtastrate", 0.1, 2.0, 2
        )
        new.player = PLAYER_VALUES.get(self.var_player.get(), AUTO)
        new.spotify_path = self.var_spotify_path.get().strip()
        new.launch_spotify_if_closed = bool(self.var_launch.get())
        new.start_minimized = bool(self.var_minimized.get())
        new.start_playing_on_launch = bool(self.var_start_playing.get())
        new.auto_update_enabled = bool(self.var_auto_update.get())
        new.fade_in_enabled = bool(self.var_fade.get())
        new.fade_in_seconds = self._read_number(
            self.var_fade_seconds, "Einblenddauer", 0.5, 30.0, 1
        )
        new.pause_on_microphone = bool(self.var_mic.get())
        new.ignore_system_sounds = bool(self.var_system_sounds.get())
        new.exception_processes = self._tree_values(self.tree_exceptions)
        new.hotkey_enable = self.var_hotkey_enable.get().strip().lower()
        new.hotkey_disable = self.var_hotkey_disable.get().strip().lower()
        parsed_hotkeys = {}
        for label, value in (
            ("Aktivieren", new.hotkey_enable),
            ("Deaktivieren", new.hotkey_disable),
        ):
            try:
                parsed_hotkeys[label] = parse_hotkey(value)
            except ValueError as exc:
                raise ValueError(f"Tastenkürzel {label}: {exc}")
        if (
            parsed_hotkeys["Aktivieren"] is not None
            and parsed_hotkeys["Aktivieren"] == parsed_hotkeys["Deaktivieren"]
        ):
            raise ValueError(
                "Aktivieren und Deaktivieren dürfen nicht dasselbe Kürzel sein."
            )
        new.validate()
        return new

    def _save(self) -> None:
        try:
            new = self._collect()
        except ValueError as exc:
            messagebox.showerror("Eingabe prüfen", str(exc), parent=self.root)
            return

        new.configured = True
        try:
            new.save()
        except Exception as exc:
            log.exception("Could not save settings")
            messagebox.showerror(
                "Speichern fehlgeschlagen",
                f"config.json konnte nicht geschrieben werden:\n{exc}",
                parent=self.root,
            )
            return

        try:
            current_autostart = is_autostart_enabled()
        except Exception:
            current_autostart = False
        wanted_autostart = bool(self.var_autostart.get())
        if wanted_autostart != current_autostart:
            try:
                set_autostart(wanted_autostart)
            except Exception as exc:
                log.exception("Could not update autostart")
                messagebox.showwarning(
                    "Autostart",
                    f"Der Autostart konnte nicht geändert werden:\n{exc}",
                    parent=self.root,
                )

        self.filler.apply_settings()

        try:
            from .hotkeys import reload as reload_hotkeys

            hotkey_errors = reload_hotkeys(self.filler)
        except Exception:
            log.exception("Could not reload the global hotkeys")
            hotkey_errors = []

        if hotkey_errors:
            messagebox.showwarning(
                "Tastenkürzel",
                "Folgende Kürzel konnten nicht registriert werden:\n\n"
                + "\n".join(hotkey_errors),
                parent=self.root,
            )
        self._close()

    def _reset_defaults(self) -> None:
        defaults = Config()
        self.var_silence.set(_format_number(defaults.silence_delay_seconds, 1))
        self.var_pause.set(_format_number(defaults.pause_delay_seconds, 1))
        self.var_threshold.set(_format_number(defaults.audio_threshold, 4))
        self.var_poll.set(_format_number(defaults.poll_interval_seconds, 2))
        self.var_player.set(PLAYER_LABELS[normalize_client(defaults.player)])
        self.var_spotify_path.set(defaults.spotify_path)
        self.var_launch.set(defaults.launch_spotify_if_closed)
        self.var_minimized.set(defaults.start_minimized)
        self.var_start_playing.set(defaults.start_playing_on_launch)
        self.var_auto_update.set(defaults.auto_update_enabled)
        self.var_fade.set(defaults.fade_in_enabled)
        self.var_fade_seconds.set(_format_number(defaults.fade_in_seconds, 1))
        self.var_mic.set(defaults.pause_on_microphone)
        self.var_system_sounds.set(defaults.ignore_system_sounds)
        self.var_hotkey_enable.set(defaults.hotkey_enable)
        self.var_hotkey_disable.set(defaults.hotkey_disable)

        self.tree_exceptions.delete(*self.tree_exceptions.get_children())
        always_exempt = set(ALWAYS_EXEMPT_PROCESSES)
        for name in defaults.exception_processes:
            if name.lower() not in always_exempt:
                self.tree_exceptions.insert("", "end", values=(name,))

        self._sync_minimized()
        self._sync_fade()

    def _cancel(self) -> None:
        self._close()

    def _close(self) -> None:
        try:
            if self._poll_job is not None:
                self.root.after_cancel(self._poll_job)
                self._poll_job = None
        except tk.TclError:
            pass
        try:
            for job in list(self._update_jobs):
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
            self._update_jobs.clear()
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _flash(self) -> None:
        # Do not toggle -topmost here. On Windows that can make the window
        # minimize itself a few seconds later when another app has focus.
        self.root.lift()
        self.root.focus_force()


class _ProcessDialog(tk.Toplevel):
    def __init__(self, parent, title: str, taken: set[str]):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result: str | None = None

        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True, padx=20, pady=18)

        tk.Label(
            outer,
            text="Programm auswählen oder Namen eintippen:",
            bg=BG,
            fg=TEXT,
            font=FONT,
        ).pack(anchor="w")
        self.var = tk.StringVar()
        combo = ttk.Combobox(
            outer,
            textvariable=self.var,
            values=_running_process_names(taken),
            width=44,
        )
        combo.pack(fill="x", pady=(8, 14))
        combo.focus_set()

        buttons = tk.Frame(outer, bg=BG)
        buttons.pack(fill="x")
        ttk.Button(
            buttons, text="Hinzufügen", style="Accent.TButton", command=self._ok
        ).pack(side="right")
        ttk.Button(buttons, text="Abbrechen", command=self._cancel).pack(
            side="right", padx=(0, 8)
        )

        self.bind("<Return>", lambda _event: self._ok())
        self.bind("<Escape>", lambda _event: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

        self.transient(parent)
        self.grab_set()
        self.after(20, lambda: _apply_dark_titlebar(self))

    def _ok(self) -> None:
        name = self.var.get().strip().lower()
        if not name:
            messagebox.showwarning(
                "Kein Name",
                "Bitte ein Programm auswählen oder eintippen.",
                parent=self,
            )
            return
        self.result = name
        self._cancel()

    def _cancel(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
