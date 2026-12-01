# Screenme

Local Windows screen recorder with a transparent control bar that stays **out of the recording**, dual audio (mic + system), HD capture, session folders, and step screenshots.

Everything runs **on your PC** - no cloud upload.

## Features

- Transparent floating controls excluded from capture (`WDA_EXCLUDEFROMCAPTURE`)
- HD screen capture via FFmpeg (`gdigrab`) + x264 / GPU encoders when available
- Microphone + system audio (WASAPI loopback); **auto-prefers external mic** and **recovers seamlessly on headphone plug/unplug** while keeping A/V in sync
- Prompts for a custom output filename when saving; each recording → folder `YYYY-MM-DD_HH-MM-SS_to_HH-MM-SS\`
- Screenshots while recording → `step_1.png`, `step_2.png`, … (rapid multi-shot, non-blocking)
- Idle screenshots → `%USERPROFILE%\Pictures\Screenme\` (outside video output folder)
- Timer resets to `00:00` on Stop
- Pause / resume, countdown, region select, global hotkeys, tray, single-instance guard
- **Stability (v1.3.0):** audio never stops the recording — if a mic/speaker is unplugged, replugged, switched, hangs, or missing entirely, Screenme records silence for the gap, keeps retrying with back-off, and resumes automatically; if FFmpeg crashes, the part already recorded is saved as `recording_recovered.mp4`; hardware-encoder failures fall back to x264; corrupt settings are reset safely
- **Fast start (v1.3.1):** never stuck on "Checking FFmpeg…" — the app is Ready instantly while FFmpeg is verified in the background (antivirus scans of `ffmpeg.exe` no longer block startup); the GPU encoder is warmed up after launch and Record uses x264 until it is warm, so recording starts in ~1 s
- Logo/icon is generated in code (`python tools\make_icon.py` regenerates `assets\screenme.ico`)

## Quick start (two zero-install release packages)

Neither package requires installing Python or FFmpeg — both come fully bundled!

### Option 1: Standalone EXE
1. Download **Screenme-standalone-*-win64.zip** from [Releases](../../releases)
2. Unzip anywhere (e.g. `C:\Tools\Screenme`)
3. Double-click **`Screenme.exe`**

### Option 2: Portable Python + `.bat` (AV/SmartScreen-friendly)
1. Download **Screenme-portable-*.zip** from [Releases](../../releases)
2. Unzip anywhere and double-click **`run_screenme.bat`**
   *(Bundles official signed Python 3.13 embeddable runtime, `PySide6-Essentials`, audio/hotkey libraries, `app\*.py`, and FFmpeg — no unsigned `Screenme.exe`, no `setup.bat`, no Python install needed!)*

Recordings: `%USERPROFILE%\Videos\Screenme\`

## From source (developers)

| Item | Notes |
|------|--------|
| **Windows** | 10 or 11 |
| **Python** | 3.10+ on PATH |
| **FFmpeg** | `bin\ffmpeg.exe` (`python tools\download_ffmpeg.py`) |

```bat
git clone https://github.com/arjncx-lang/Screenme.git
cd Screenme
python tools\download_ffmpeg.py
setup.bat
run_screenme.bat
```

Or:

```bat
python -m pip install -r requirements.txt
python -m app.main
```

## Hotkeys

| Action | Default |
|--------|---------|
| Start / Stop | `Ctrl+Shift+R` |
| Pause / Resume | `Ctrl+Shift+P` |
| Abort | `Ctrl+Shift+X` |

## Privacy / corporate notes

- Capture, encode, and save are **fully local**
- No account, no telemetry server in this app
- Screen/mic tools may still need IT approval on locked-down devices
- FFmpeg is **not** committed to git (too large); use Releases or `tools\download_ffmpeg.py`

## License

MIT - see [LICENSE](LICENSE).

FFmpeg is under its own licenses (GPL/LGPL depending on build). See the FFmpeg project for details.
