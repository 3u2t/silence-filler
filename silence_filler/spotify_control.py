from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path

from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)

from .players import (
    AUTO,
    CLIENT_LABELS,
    RUSTIFY,
    client_for_app_id,
    normalize_client,
    resolve_launch_path,
    running_clients,
)

PLAYING = PlaybackStatus.PLAYING


class SpotifyController:
    """Controls Spotify or Rustify through the Windows media session API.

    No API key and no Premium subscription are required: this uses the same
    media session that the play/pause keys on a keyboard talk to. Rustify
    exposes its playback through the same SMTC API as the official Spotify
    desktop app.
    """

    def __init__(self, cfg, log: logging.Logger):
        self.cfg = cfg
        self.log = log
        self._manager = None

    async def start(self) -> None:
        try:
            self._manager = await SessionManager.request_async()
            self.log.info("Windows media session manager ready")
        except Exception as exc:
            self.log.error("Could not access Windows media sessions: %s", exc)

    @staticmethod
    def _session_client(session) -> str | None:
        try:
            return client_for_app_id(session.source_app_user_model_id)
        except Exception:
            return None

    @staticmethod
    def _session_playing(session) -> bool:
        try:
            return session.get_playback_info().playback_status == PLAYING
        except Exception:
            return False

    @staticmethod
    def _session_priority(client: str, preferred: str | None) -> tuple[int, int]:
        return (0 if preferred == client else 1, 0 if client == RUSTIFY else 1)

    async def _find_session(self):
        if self._manager is None:
            await self.start()
        if self._manager is None:
            return None

        wanted = normalize_client(self.cfg.player)
        matches: list[tuple[str, object]] = []
        try:
            for session in self._manager.get_sessions():
                client = self._session_client(session)
                if client is None:
                    continue
                if wanted != AUTO and client != wanted:
                    continue
                matches.append((client, session))
        except Exception as exc:
            self.log.debug("Could not list media sessions: %s", exc)
            return None

        if not matches:
            return None

        if wanted != AUTO:
            return matches[0][1]

        preferred = None
        target = resolve_launch_path(self.cfg.spotify_path, AUTO)
        if target is not None:
            preferred = target[0]

        playing = [item for item in matches if self._session_playing(item[1])]
        pool = playing or matches
        pool.sort(key=lambda item: self._session_priority(item[0], preferred))
        return pool[0][1]

    def _desired_label(self) -> str:
        player = normalize_client(self.cfg.player)
        return CLIENT_LABELS.get(player, "Spotify/Rustify")

    async def playback_status(self):
        session = await self._find_session()
        if session is None:
            return None
        try:
            return session.get_playback_info().playback_status
        except Exception:
            return None

    async def play(self, before_start=None, on_requested=None, on_started=None) -> bool:
        """Start playback.

        Optional hooks let the caller fade the output in: ``before_start``
        runs just before play is requested, ``on_requested`` right after the
        request was sent (to catch a freshly opened audio session), and
        ``on_started`` once playback is confirmed.
        """
        session = await self._find_session()

        if session is None and self.cfg.launch_spotify_if_closed:
            target = resolve_launch_path(self.cfg.spotify_path, self.cfg.player)
            running = running_clients()

            if target is None and normalize_client(self.cfg.player) == AUTO:
                # A portable copy may already be running without a session.
                if len(running) == 1:
                    target = (next(iter(running)), None)

            if target is None:
                self.log.error(
                    "%s not found; set the program path in the settings",
                    self._desired_label(),
                )
                return False

            target_client, target_path = target
            if target_client not in running:
                if target_path is None or not self._launch(target_client, target_path):
                    return False

            # Wait for the client to register its media session. Rustify needs
            # a moment on a cold start before it appears in SMTC.
            for _ in range(30):
                await asyncio.sleep(0.5)
                session = await self._find_session()
                if session is not None:
                    break

        if session is None:
            self.log.warning("No %s media session found", self._desired_label())
            return False

        client = self._session_client(session) or normalize_client(self.cfg.player)
        label = CLIENT_LABELS.get(client, "Music")
        try:
            info = session.get_playback_info()
            if info.playback_status == PLAYING:
                return True

            if before_start is not None:
                before_start(client)

            requested = False
            # A cold start sometimes ignores the first play request, so try twice.
            for attempt in range(2):
                ok = await session.try_play_async()
                self.log.info("%s try_play (attempt %d) -> %s", label, attempt + 1, ok)
                if on_requested is not None and not requested:
                    requested = True
                    on_requested(client)
                for _ in range(10):
                    await asyncio.sleep(0.25)
                    if session.get_playback_info().playback_status == PLAYING:
                        if on_started is not None:
                            on_started(client)
                        return True
                await asyncio.sleep(0.5)
        except Exception as exc:
            self.log.warning("%s play failed: %s", label, exc)
        return False

    async def pause(self) -> bool:
        session = await self._find_session()
        if session is None:
            return True  # nothing to pause
        client = self._session_client(session) or normalize_client(self.cfg.player)
        label = CLIENT_LABELS.get(client, "Music")
        try:
            if session.get_playback_info().playback_status != PLAYING:
                return True
            ok = await session.try_pause_async()
            self.log.info("%s try_pause -> %s", label, ok)
            for _ in range(5):
                await asyncio.sleep(0.2)
                if session.get_playback_info().playback_status != PLAYING:
                    return True
            return False
        except Exception as exc:
            self.log.warning("%s pause failed: %s", label, exc)
            return False

    def _launch(self, client: str, path: Path) -> bool:
        if not path.is_file():
            self.log.error("%s not found (checked %s)", path.name, path)
            return False

        args = [str(path)]
        if self.cfg.start_minimized:
            # Rustify only understands its own autostart switch. Passing
            # Spotify's --minimized would simply be ignored.
            args.append("--autostart-minimized" if client == RUSTIFY else "--minimized")
        try:
            subprocess.Popen(
                args,
                cwd=str(path.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.log.info("Launched %s: %s", CLIENT_LABELS.get(client, client), path)
            return True
        except Exception as exc:
            self.log.error("Could not launch %s: %s", CLIENT_LABELS.get(client, client), exc)
            return False
