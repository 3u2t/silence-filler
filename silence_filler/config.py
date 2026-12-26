from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

from .players import (
    ALWAYS_EXEMPT_PROCESSES,
    default_player_path,
    normalize_client,
    resolve_launch_path,
)


def _data_dir() -> Path:
    """Where config and log live.

    A frozen (installed) build keeps its state in %APPDATA%, so the program
    folder stays read-only and an update does not overwrite user settings.
    Running from source keeps the old behaviour and writes next to app.py.
    """
    override = os.environ.get("SILENCE_FILLER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if getattr(sys, "frozen", False):
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "Silence Filler"
        return Path.home() / "AppData" / "Roaming" / "Silence Filler"
    return Path(__file__).resolve().parent.parent


APP_DIR = _data_dir()
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "silence-filler.log"

log = logging.getLogger(__name__)


@dataclass
class Config:
    # Master switch for the automatic behaviour. Toggled from the tray menu or
    # the global hotkeys; persisted so a restart keeps the last state.
    enabled: bool = True
    # Internal: set after the settings were saved once. Later starts then go
    # straight to the tray instead of opening the settings window again.
    configured: bool = False
    # Global keyboard shortcuts. An empty string disables that shortcut.
    hotkey_enable: str = "ctrl+alt+shift+a"
    hotkey_disable: str = "ctrl+alt+shift+d"
    # Which music client to control: "auto", "spotify" or "rustify".
    player: str = "auto"
    # How long everything has to be silent before music starts.
    silence_delay_seconds: float = 4.0
    # How long other audio has to play before music is paused again.
    pause_delay_seconds: float = 0.8
    # Per-session peak level (0..1) that counts as "audio is playing".
    audio_threshold: float = 0.0015
    # How often the audio sessions are sampled.
    poll_interval_seconds: float = 0.25

    # Apps that are exempt: their sound and their microphone use never pause
    # music. Add e.g. discord.exe here to keep music running during a call.
    # spotify.exe, rustify.exe -> our own playback must not block itself
    # windhawk.exe -> a Windhawk mod mirrors the system audio peak
    # voicemod.exe, ... -> tools that keep the microphone open all the time
    exception_processes: list[str] = field(
        default_factory=lambda: [
            "spotify.exe",
            "rustify.exe",
            "windhawk.exe",
            "discord.exe",
            "discordptb.exe",
            "yapper.exe",
            "voicemod.exe",
            "hxn-srv-audio-engine.exe",
            "nvidia broadcast.exe",
        ]
    )

    # Start the music client if it is not running at all.
    launch_spotify_if_closed: bool = True
    # Path to Spotify.exe or Rustify.exe. Kept under the old key so existing
    # config files keep working.
    spotify_path: str = field(default_factory=default_player_path)
    start_minimized: bool = True

    # Do not start music while the microphone is being captured (Discord call,
    # Teams/Zoom meeting, ...). Uses active WASAPI capture sessions.
    pause_on_microphone: bool = True

    # Windows error/notification sounds are played by the special "System
    # Sounds" session (PID 0). They are short and should never pause music.
    ignore_system_sounds: bool = True

    # Also start music on launch when the PC is already silent.
    start_playing_on_launch: bool = False

    # Check GitHub Releases for a newer version and install it automatically.
    auto_update_enabled: bool = True

    # Fade the music in from silence when Silence Filler starts it, so it
    # doesn't suddenly blast at full volume.
    fade_in_enabled: bool = True
    fade_in_seconds: float = 3.0

    def validate(self) -> None:
        self.player = normalize_client(self.player)
        self.hotkey_enable = str(self.hotkey_enable).strip().lower()
        self.hotkey_disable = str(self.hotkey_disable).strip().lower()
        self.silence_delay_seconds = max(0.5, float(self.silence_delay_seconds))
        self.pause_delay_seconds = max(0.1, float(self.pause_delay_seconds))
        self.audio_threshold = min(0.5, max(0.0, float(self.audio_threshold)))
        self.poll_interval_seconds = min(2.0, max(0.1, float(self.poll_interval_seconds)))
        self.auto_update_enabled = bool(self.auto_update_enabled)
        self.fade_in_seconds = min(30.0, max(0.5, float(self.fade_in_seconds)))
        self.spotify_path = str(self.spotify_path or "").strip()

        cleaned: list[str] = []
        for name in self.exception_processes:
            name = str(name).strip().lower()
            if name and name not in cleaned:
                cleaned.append(name)
        # The clients we control must never count as competing audio. Insert
        # them first in a stable order, including for older config files.
        for name in reversed(ALWAYS_EXEMPT_PROCESSES):
            if name in cleaned:
                cleaned.remove(name)
            cleaned.insert(0, name)
        self.exception_processes = cleaned

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        migrated = False
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cls._migrate(data)
                    # Existing configs from before this flag have been in use
                    # already, so they should keep starting quietly in the tray.
                    if "configured" not in data:
                        data["configured"] = True
                        migrated = True
                    cls._apply(cfg, data)
            except Exception as exc:
                log.warning("Could not read %s (%s); using defaults", CONFIG_PATH, exc)
        else:
            try:
                cfg.save()
                log.info("Created default config at %s", CONFIG_PATH)
            except Exception as exc:
                log.warning("Could not write default config: %s", exc)
        cfg.validate()
        if cls._repair_player_path(cfg):
            migrated = True
        if migrated:
            try:
                cfg.save()
            except Exception as exc:
                log.warning("Could not save migrated config: %s", exc)
        return cfg

    @staticmethod
    def _repair_player_path(cfg: "Config") -> bool:
        """Replace a missing Spotify path with the detected client.

        Existing installs point at Spotify.exe. After switching to Rustify that
        path is gone, so the config is updated to the Rustify installation (or
        to whichever client is actually available).
        """
        target = resolve_launch_path(cfg.spotify_path, cfg.player)
        if target is None:
            return False
        _, path = target
        if str(path) == cfg.spotify_path:
            return False
        cfg.spotify_path = str(path)
        log.info("Updated music program path to %s", cfg.spotify_path)
        return True

    @staticmethod
    def _migrate(data: dict) -> None:
        """Older configs kept separate lists for sound and microphone."""
        if "exception_processes" in data:
            return
        merged: list[str] = []
        found = False
        for key in ("exclude_processes", "mic_ignore_processes"):
            value = data.get(key)
            if not isinstance(value, list):
                continue
            found = True
            for name in value:
                name = str(name).strip().lower()
                if name and name not in merged:
                    merged.append(name)
        if found:
            data["exception_processes"] = merged

    @staticmethod
    def _apply(cfg: "Config", data: dict) -> None:
        defaults = Config()
        for f in fields(Config):
            if f.name not in data:
                continue
            value = data[f.name]
            default = getattr(defaults, f.name)
            try:
                if isinstance(default, bool):
                    if isinstance(value, str):
                        value = value.strip().lower() in {"1", "true", "yes", "on"}
                    else:
                        value = bool(value)
                elif isinstance(default, float):
                    value = float(value)
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, str):
                    if not isinstance(value, str):
                        raise TypeError("string expected")
                elif isinstance(default, list):
                    if not isinstance(value, list):
                        raise TypeError("list expected")
                    value = [str(v) for v in value]
            except (TypeError, ValueError):
                log.warning("Invalid value for %s in config; keeping default", f.name)
                continue
            setattr(cfg, f.name, value)

    def save(self) -> None:
        data = {f.name: getattr(self, f.name) for f in fields(Config)}
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temporary file first so a crash cannot leave a truncated
        # config.json behind.
        temp_path = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
        temp_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        os.replace(temp_path, CONFIG_PATH)

    def reload(self) -> None:
        """Reload config.json in place so every component sees the new values."""
        fresh = Config.load()
        for f in fields(Config):
            setattr(self, f.name, getattr(fresh, f.name))
