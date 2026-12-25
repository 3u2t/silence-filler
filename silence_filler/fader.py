from __future__ import annotations

import asyncio
import logging
import os
import time

import psutil
from pycaw.api.audiopolicy import IAudioSessionControl2, ISimpleAudioVolume
from pycaw.constants import EDataFlow

from .audio_monitor import _DeviceSessionManager
from .players import PROCESS_NAMES

# Update interval for the volume ramp. Short enough to sound smooth, long
# enough to keep the COM calls and the event loop cheap.
FADE_TICK_SECONDS = 0.04
# A cold-started client may only create its audio session once playback
# begins. Wait a moment for it so the fade can still start near silence.
SESSION_WAIT_SECONDS = 2.0


class VolumeFader:
    """Fades the music client's mixer volume in from silence.

    Uses the per-session volume of the default output device, so Windows'
    master volume and other apps are left alone. The volume that was active
    before the fade is used as the target and restored if the fade is
    cancelled (for example because playback failed or was paused).
    """

    def __init__(self, cfg, log: logging.Logger):
        self.cfg = cfg
        self.log = log
        self._manager = _DeviceSessionManager(EDataFlow.eRender.value, log)
        self._wait_task: asyncio.Task | None = None
        self._fade_task: asyncio.Task | None = None
        # (ISimpleAudioVolume, target volume, process id)
        self._armed: list[tuple[object, float, int]] = []
        self._armed_pids: set[int] = set()

    # ------------------------------------------------------------- discovery

    def _sessions_for(self, client: str) -> list[tuple[object, int]]:
        process_name = PROCESS_NAMES.get(client)
        if not process_name:
            return []
        manager = self._manager.get()
        if manager is None:
            return []
        try:
            enumerator = manager.GetSessionEnumerator()
            count = enumerator.GetCount()
        except Exception as exc:
            self.log.debug("Could not enumerate audio sessions for fade-in: %s", exc)
            return []

        found = []
        for i in range(count):
            try:
                control = enumerator.GetSession(i)
                if control is None:
                    continue
                control2 = control.QueryInterface(IAudioSessionControl2)
                pid = control2.GetProcessId()
                if not pid or pid == os.getpid():
                    continue
                try:
                    name = psutil.Process(pid).name()
                except Exception:
                    continue
                if name.lower() != process_name:
                    continue
                volume = control2.QueryInterface(ISimpleAudioVolume)
                found.append((volume, pid))
            except Exception:
                continue
        return found

    def _lower_existing(self, client: str) -> None:
        """Remember the current volume and drop the session to silence."""
        for volume, pid in self._sessions_for(client):
            if pid in self._armed_pids:
                continue
            try:
                target = float(volume.GetMasterVolume())
                volume.SetMasterVolume(0.0, None)
            except Exception as exc:
                self.log.debug("Could not prepare audio session for fade-in: %s", exc)
                continue
            self._armed.append((volume, target, pid))
            self._armed_pids.add(pid)
            self.log.debug(
                "Prepared %s fade-in from 0 to %.0f%%", client, target * 100.0
            )

    # ---------------------------------------------------------------- public

    def prepare(self, client: str | None) -> None:
        """Lower the client's existing session before playback starts."""
        self.abort(restore=True)
        if client is None or not self.cfg.fade_in_enabled:
            return
        self._lower_existing(client)

    def arm(self, client: str | None) -> None:
        """Catch and silence a new audio session while play is requested."""
        if client is None or not self.cfg.fade_in_enabled:
            return
        self._lower_existing(client)
        if self._armed:
            return
        if self._wait_task is not None and not self._wait_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._wait_task = loop.create_task(self._watch_sessions(client))

    def start_fade(self, client: str | None) -> None:
        """Start fading in once the player reports that it is playing."""
        if client is None or not self.cfg.fade_in_enabled:
            self.abort(restore=True)
            return
        self._cancel_wait()
        self._lower_existing(client)
        if self._fade_task is not None and not self._fade_task.done():
            return
        duration = max(0.1, float(self.cfg.fade_in_seconds))
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No event loop (unexpected): restore rather than leave it quiet.
            self.abort(restore=True)
            return
        self._fade_task = loop.create_task(self._fade(client, duration))

    def abort(self, restore: bool = True) -> None:
        """Cancel a running fade and optionally restore the target volume."""
        self._cancel_wait()
        task = self._fade_task
        self._fade_task = None
        if task is not None and not task.done():
            task.cancel()
        armed = self._armed
        self._armed = []
        self._armed_pids = set()
        if not restore:
            return
        for volume, target, _pid in armed:
            try:
                volume.SetMasterVolume(float(target), None)
            except Exception:
                continue

    # ---------------------------------------------------------------- fading

    def _cancel_wait(self) -> None:
        task = self._wait_task
        self._wait_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _watch_sessions(self, client: str) -> None:
        """Poll briefly for the session a cold-started client just created."""
        deadline = time.monotonic() + SESSION_WAIT_SECONDS
        try:
            while time.monotonic() < deadline and not self._armed:
                await asyncio.sleep(0.02)
                self._lower_existing(client)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.log.debug("Fade-in session watch stopped", exc_info=True)
        finally:
            if self._wait_task is asyncio.current_task():
                self._wait_task = None

    def _apply(self, fraction: float) -> None:
        alive = []
        for volume, target, pid in self._armed:
            try:
                level = target if fraction >= 1.0 else target * fraction
                volume.SetMasterVolume(float(level), None)
                alive.append((volume, target, pid))
            except Exception:
                continue
        self._armed = alive
        self._armed_pids = {pid for _volume, _target, pid in alive}

    def _restore_current(self) -> None:
        for volume, target, _pid in self._armed:
            try:
                volume.SetMasterVolume(float(target), None)
            except Exception:
                continue

    async def _fade(self, client: str, duration: float) -> None:
        try:
            if not self._armed:
                deadline = time.monotonic() + SESSION_WAIT_SECONDS
                while not self._armed and time.monotonic() < deadline:
                    self._lower_existing(client)
                    if not self._armed:
                        await asyncio.sleep(0.02)
            if not self._armed:
                self.log.info("Fade-in skipped: no audio session for %s yet", client)
                return

            self.log.info(
                "Fading %s in over %.1fs (from 0 to %.0f%%)",
                client,
                duration,
                self._armed[0][1] * 100.0,
            )
            start = time.monotonic()
            while True:
                elapsed = time.monotonic() - start
                if elapsed >= duration:
                    self._apply(1.0)
                    self.log.info("Fade-in complete (%s)", client)
                    return
                fraction = elapsed / duration
                # Quadratic curve: starts barely audible and opens up gently.
                self._apply(fraction * fraction)
                if not self._armed:
                    self.log.debug("Fade-in stopped: audio session disappeared")
                    return
                await asyncio.sleep(FADE_TICK_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.log.exception("Fade-in failed")
            self._restore_current()
        finally:
            if self._fade_task is asyncio.current_task():
                self._fade_task = None
                self._armed = []
                self._armed_pids = set()
