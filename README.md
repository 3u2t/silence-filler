# Silence Filler

A small Windows tray app that keeps your music playing while the PC is quiet and pauses it as soon as something else makes noise. It works with the official Spotify desktop app and with [Rustify](https://github.com/Davidonchik/rustify).

I built this for a pretty specific annoyance: I'm listening to music, open a YouTube video, and the music keeps playing over it. Or I pause the video to read something, and the sudden silence is louder than the video was. Silence Filler handles that back and forth automatically. When another app starts playing audio, the music pauses. When everything goes quiet again for a few seconds, it picks up where it left off.

![Settings window](docs/settings.png)

The settings window is in German, since that's the language I use it in. The code and this README are in English.

## What it does

- Watches the Windows audio mixer and checks the peak level of every app's audio session.
- After 4 seconds of silence, resumes the music and fades it in from silence instead of jumping straight to full volume. On by default, adjustable or can be turned off in the settings.
- When another app starts playing audio, pauses the music after 0.8 seconds.
- While the microphone is in use (Discord, Teams, Zoom, etc.), the music stays paused even when nobody is talking.
- Starts Spotify or Rustify if it isn't running.
- Lives in the system tray and has a settings window, so there's no config file to edit by hand.
- Adds global keyboard shortcuts to turn autofill on and off from anywhere.
- Updates itself automatically from GitHub Releases: it checks after startup and every 6 hours, verifies and installs the new executable, then restarts quietly in the tray.

No account, API key, or Premium subscription is involved. Playback is controlled through the same Windows media API (SMTC) that the play/pause keys on your keyboard use, so if the player responds to the media keys, Silence Filler can control it too.

## Requirements

- Windows 10 or 11
- The Spotify desktop app or Rustify (tested with Rustify 0.1.8). The Spotify web player doesn't expose SMTC controls.
- Python 3.10+ only if you run from source or build the executable (developed on 3.12)

## Install as a Windows app

The repo includes a small PyInstaller build and a per-user installer. The installed copy is a single `SilenceFiller.exe`, so Python is not needed on the machine that runs it.

```powershell
.\build.ps1
powershell -ExecutionPolicy Bypass -File .\packaging\install.ps1
```

`build.ps1` creates `dist\SilenceFiller.exe` and installs PyInstaller into `.venv` if it isn't there yet. The installer copies the exe to `%LOCALAPPDATA%\Programs\Silence Filler`, adds a Start Menu entry, registers the app under Settings > Apps, and creates an autostart shortcut. On the first install it picks up your existing `config.json`.

After that, search for "Silence Filler" in the Start Menu. The first start opens the settings window once. Once you've saved your settings, launching the app goes straight to the tray; if it's already running, launching it again does nothing. Open the settings from the tray icon. Autostart starts it quietly in the tray. Uninstall it from Settings > Apps > Installed apps, or run `uninstall.ps1` from the install folder.

The installed version keeps its settings and log in `%APPDATA%\Silence Filler`. The source version keeps them next to `app.py`.

## Setup

```bat
setup.bat
```

This creates a virtual environment and installs the packages from `requirements.txt`.

To start it:

- `start.vbs` starts the app in the tray without a console window.
- `start-console.bat` runs it in a console with logging, which is useful while testing.
- `python app.py --no-tray --debug` runs it directly with verbose output.

### Autostart

```powershell
powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1
```

This drops a shortcut into the user's Startup folder. To remove it:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1
```

## Tray menu

- Current status (silent, audio playing, microphone in use, music playing)
- Autofill on/off
- Play or pause the music manually
- Settings...
- Open log
- Quit

Double-clicking the tray icon also opens the settings window.

## Enable and disable

"Autofill on/off" in the tray menu is the master switch. Two global hotkeys do the same thing without opening the menu:

- `Ctrl+Alt+Shift+A` turns autofill on.
- `Ctrl+Alt+Shift+D` turns autofill off.

They work system-wide, even when the settings window is closed. You can change both under **Weitere Einstellungen > Tastenkürzel**; leave a field empty to disable that hotkey. Deactivating stops the music from being started or paused automatically, and activating turns that behaviour back on. The state is saved in `config.json`, so it survives a restart.

## Settings

Changes apply as soon as you hit Save. No restart needed. Saving once also marks setup as done, so future starts go straight to the tray instead of opening the settings window.

The window is dark and deliberately minimal. The main screen only shows what you normally touch:

- How many seconds of silence before the music starts.
- How many seconds of other audio before the music pauses.
- Stay paused while the microphone is in use (calls, meetings, etc.).
- Fade the music in when it starts (on by default).

Everything else lives one click away under **Weitere Einstellungen**:

**Wiedergabe**

- Start Spotify or Rustify when it's closed, and whether to start it minimized.
- Start playing immediately on launch if the PC is already silent.
- Music client: Automatic, Spotify, or Rustify. Automatic uses the configured or running client and otherwise looks for the usual installation.
- Path to `Spotify.exe` or `Rustify.exe`, if it's installed somewhere unusual. If the saved path no longer exists, Silence Filler finds the installed client and updates the path itself.
- How long the fade-in takes.

**Tastenkürzel**

- Global shortcuts to turn autofill on and off. Defaults are `Ctrl+Alt+Shift+A` and `Ctrl+Alt+Shift+D`.
- Leave a field empty to disable that shortcut. If Windows or another app already owns a combination, saving shows a warning.

**Ausnahmen**

- Apps whose audio and microphone use should never pause the music. Discord, Discord PTB, and Yapper are already in the list.
- The same list covers both audio and microphone. Spotify and Rustify themselves are always exempt.
- Windows system sounds (error beeps, notification dings) are ignored by default. The checkbox can turn that off.
- "Hinzufügen..." shows a list of running programs, or you can type a process name.

**Audio**

- Peak threshold and polling interval, in case detection is too sensitive or too slow.

**System & Updates**

- Start with Windows (adds or removes the Startup shortcut).
- Automatic updates: check or install new versions from GitHub Releases, and a button to check right now.

**Werkzeuge**

- Quick actions: play/pause the music, open the log or `config.json`.

## Configuration

Settings are stored in `%APPDATA%\Silence Filler\config.json` for the installed app, and in `config.json` next to `app.py` when running from source. You shouldn't need to touch it, but here's what's in there:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master switch for the automatic behaviour. |
| `configured` | `false` | Set after the first save; later starts go straight to the tray. Existing configs count as configured. |
| `hotkey_enable` | `ctrl+alt+shift+a` | Global shortcut that turns autofill on. |
| `hotkey_disable` | `ctrl+alt+shift+d` | Global shortcut that turns autofill off. |
| `player` | `auto` | Music client: `auto`, `spotify`, or `rustify`. |
| `silence_delay_seconds` | `4.0` | Seconds of silence before the music starts. |
| `pause_delay_seconds` | `0.8` | Seconds of other audio before the music pauses. |
| `audio_threshold` | `0.0015` | Peak level (0-1) that counts as "playing audio". |
| `poll_interval_seconds` | `0.25` | How often audio sessions are sampled. |
| `exception_processes` | Spotify, Rustify, Discord, Discord PTB, Yapper, a few audio tools | Apps that never pause the music. |
| `launch_spotify_if_closed` | `true` | Start the music client if it isn't running. |
| `spotify_path` | detected `Rustify.exe` or `Spotify.exe` | Path to the music program (the key name is kept for older configs). |
| `start_minimized` | `true` | Open the music client minimized when the app starts it. |
| `pause_on_microphone` | `true` | Don't start the music while the mic is in use. |
| `ignore_system_sounds` | `true` | Ignore short Windows system sounds. |
| `start_playing_on_launch` | `false` | Start playing on launch if the PC is already silent. |
| `auto_update_enabled` | `true` | Check GitHub Releases and install updates automatically. |
| `fade_in_enabled` | `true` | Fade the music in when Silence Filler starts or resumes it. |
| `fade_in_seconds` | `3.0` | Length of the fade-in in seconds (0.5–30). |

`config.json` is gitignored. On a fresh clone the app creates it with the defaults above.

## Updates

The installed app keeps itself up to date. It asks GitHub for the newest release of this repository shortly after startup and then every 6 hours. When a newer version exists, it downloads `SilenceFiller.exe`, checks its SHA-256 checksum and embedded file version, swaps it into the install folder and restarts itself quietly in the tray. Your settings stay untouched because they live in `%APPDATA%\Silence Filler`.

Automatically updating is on by default. You can turn it off under **Weitere Einstellungen > System & Updates**; the **Jetzt nach Updates suchen** button next to it checks immediately, asks before installing and shows whether you're already on the latest version. Only the installed copy (`%LOCALAPPDATA%\Programs\Silence Filler\SilenceFiller.exe`) updates itself; when you run from source, pull and rebuild with `build.ps1`.

Releases are published from this repository with:

```powershell
.\build.ps1
powershell -ExecutionPolicy Bypass -File .\packaging\release.ps1 -Notes "What changed in this version."
```

That uploads `SilenceFiller.exe` and its `.sha256` checksum file as a GitHub Release for the current version tag (`v1.8.0` for example). The updater only accepts releases that have both files.

## How it works

The app enumerates the audio sessions on the default output device through `IAudioSessionManager2` (via pycaw) and reads each session's peak meter. A session counts as "playing" when its peak goes above the threshold. The session's process ID is mapped to an executable name with psutil, which is what the exception list matches against.

Playback is controlled through the Windows Global System Media Transport Controls (via winsdk). That's the same API the hardware media keys use, so no credentials are needed. Spotify and Rustify both expose an SMTC session; Rustify calls its session `Rustify.exe`. When starting the client, Silence Filler passes `--minimized` to Spotify and `--autostart-minimized` to Rustify, and waits a moment for a cold-started Rustify to appear in SMTC before hitting play. Rustify 0.1.8 predates its minimized autostart switch, so that version opens its window normally; the flag is already in place for newer builds.

The fade-in uses the music client's own session volume in the Windows mixer (`ISimpleAudioVolume`), so the system volume and other apps stay untouched. Before playback starts, Silence Filler remembers the client's current session volume and turns that session down to zero. Once the player reports that it's playing, the volume ramps back up to the remembered level over the configured time on a gentle curve. If playback fails or gets paused mid-fade, the remembered volume is put back. If the client had to be launched first and only creates its audio session once playback begins, Silence Filler catches that session as soon as it appears. Fade-in is on by default (3 seconds), sits on the main screen and the duration is under **Weitere Einstellungen > Wiedergabe**.

Microphone usage is detected the same way, but on the capture device. If any non-exempt process has an active capture session, the mic counts as busy.

A few details that matter in practice:

- Windows plays error and notification sounds in a special session with PID 0. It's ignored by default; otherwise every error beep would pause the music.
- Some tools (Voicemod, NVIDIA Broadcast, audio routing mods) keep a session or the microphone open all the time. They're good candidates for the exception list.
- Only the default output device is monitored. Audio playing on a second device isn't seen.

## Behavior notes

- The first launch doesn't start the music just because the PC is quiet. It waits for an audio-to-silence transition, so it won't surprise you at boot. This can be changed in the settings.
- If you pause the music yourself, it stays paused until the next audio-to-silence transition.
- If the music is already playing when the app starts, the app takes over and will pause it when other audio appears.
- The fade applies whenever Silence Filler starts or resumes playback, including the tray and settings play buttons. If you start playback yourself in the player, its volume is left alone.
- During long pauses in a video (longer than the silence delay), the music can briefly start. Increase the silence delay if that's annoying.
- Both Spotify and Rustify are always on the exception list, so neither player's own audio is mistaken for another app and pauses itself.
- Only one instance can run at a time. A Windows mutex makes a second instance exit immediately.

## Troubleshooting

**The music doesn't start**

- Open the player manually and play a track once. After that the app can resume playback. This matters most for Rustify: it only shows a media session once a track is loaded.
- Under **Weitere Einstellungen > Wiedergabe**, make sure the music client and program path point to what you actually use. Automatic should pick Rustify if only Rustify is installed.
- Check `silence-filler.log`.

**The music doesn't pause when YouTube is playing**

- Make sure the browser isn't in the exceptions list.
- The log shows which app was detected as the audio source.

**The music starts during a Discord call**

- Discord and Discord PTB are exceptions by default. Remove them if you want the music to pause during calls.
- Look for `Microphone in use:` in the log. If another tool keeps the mic open (Voicemod, NVIDIA Broadcast, dictation software), add it to the exceptions.

**Rustify doesn't respond**

- Rustify needs to be running and have a track loaded so its SMTC session (`Rustify.exe`) exists.
- If you switched from Spotify to Rustify, the old `Spotify.exe` path in `config.json` is replaced automatically on the next start. You can also pick Rustify under **Weitere Einstellungen > Wiedergabe**.

**The update doesn't install**

- Updates only work for the installed app, not when running from source.
- Look for `Update … available`, `Downloading update` or `Automatic update failed` in `silence-filler.log`.
- Silence Filler needs to reach `api.github.com` and `github.com`. If GitHub is blocked or unreachable, the tray app keeps working as usual and tries again later.
- A failed download or a checksum/version mismatch is discarded without touching the working executable.

**Tray icon is missing**

- Windows 11 hides new tray icons in the overflow menu (the arrow next to the clock) more often than it should.
- Run `start-console.bat` to see errors.

## Uninstall

If you installed the app: open Settings > Apps > Installed apps, find "Silence Filler", and choose Uninstall. The uninstaller removes the Start Menu entry, autostart, and the program files. Your settings in `%APPDATA%\Silence Filler` are kept unless you remove them yourself.

If you run from source:

1. Quit from the tray menu.
2. Remove the autostart entry (see above).
3. Delete the folder.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE). Use it, modify it, share it. Just don't sell it or use it commercially.
