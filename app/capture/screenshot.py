"""Still image capture of the screen (same region as recording settings)."""

from __future__ import annotations

import logging
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from app.capture.devices import resolve_capture_geometry
from app.core.ffmpeg_finder import find_ffmpeg
from app.core.paths import default_standalone_screenshots_dir
from app.core.settings import Settings

log = logging.getLogger("screenme.screenshot")

# Matches step_1.png, step_2.png, …
_STEP_RE = re.compile(r"^step_(\d+)\.png$", re.IGNORECASE)


def capture_screenshot(settings: Settings, dest: Path) -> Path:
    """
    Capture one PNG of the configured capture area into dest.
    Uses FFmpeg gdigrab (respects WDA_EXCLUDEFROMCAPTURE for the overlay).
    """
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("FFmpeg not found — cannot capture screenshot")

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    ox, oy, w, h = resolve_capture_geometry(
        settings.capture_mode,
        settings.monitor_index,
        (settings.region_x, settings.region_y, settings.region_w, settings.region_h),
    )

    cmd = [
        str(ff),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "gdigrab",
        "-framerate",
        "1",
        "-offset_x",
        str(ox),
        "-offset_y",
        str(oy),
        "-video_size",
        f"{w}x{h}",
        "-draw_mouse",
        "1" if settings.show_cursor else "0",
        "-i",
        "desktop",
        "-frames:v",
        "1",
        str(dest),
    ]

    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=creation,
    )
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size < 100:
        raise RuntimeError(
            f"Screenshot failed: {(proc.stderr or proc.stdout or 'unknown error')[:400]}"
        )
    log.info("Screenshot saved: %s", dest)
    return dest


# Thread-safe step reservation so rapid taps never collide on the same step_N.png
_step_lock = __import__("threading").Lock()
_reserved_steps: dict[str, int] = {}


def next_step_number(session_dir: Path) -> int:
    """
    Next step N for step_N.png in the recording session folder.
    Reserves the number immediately (creates empty placeholder) so concurrent
    taps get step_1, step_2, step_3… without clobbering each other.
    """
    session_dir = Path(session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    key = str(session_dir.resolve())
    with _step_lock:
        highest = _reserved_steps.get(key, 0)
        for p in session_dir.iterdir():
            if not p.is_file():
                continue
            m = _STEP_RE.match(p.name)
            if m:
                highest = max(highest, int(m.group(1)))
        n = highest + 1
        _reserved_steps[key] = n
        # Touch placeholder so the next call sees this file even before encode finishes
        placeholder = session_dir / f"step_{n}.png"
        if not placeholder.exists():
            try:
                placeholder.write_bytes(b"")
            except Exception:
                pass
        return n


def default_screenshot_path(
    settings: Settings,
    session_dir: Path | None = None,
    *,
    recording_active: bool = False,
) -> Path:
    """
    - While recording:  <session_folder>/step_1.png, step_2.png, …
    - Not recording:    %USERPROFILE%\\Pictures\\Screenme\\ (outside video output folder)
    """
    if recording_active and session_dir is not None:
        session_dir.mkdir(parents=True, exist_ok=True)
        n = next_step_number(session_dir)
        return session_dir / f"step_{n}.png"

    # Idle captures live outside the recording output folder
    base = default_standalone_screenshots_dir()
    now = datetime.now()
    day = base / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    # Include milliseconds so rapid idle shots never collide
    name = f"screenshot_{now.strftime('%H-%M-%S')}_{now.microsecond // 1000:03d}.png"
    path = day / name
    n = 1
    while path.exists():
        path = day / f"screenshot_{now.strftime('%H-%M-%S')}_{now.microsecond // 1000:03d}_{n}.png"
        n += 1
    return path
