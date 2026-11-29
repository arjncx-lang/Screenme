"""Project paths and runtime directories."""

from __future__ import annotations

import sys
from pathlib import Path


def project_root() -> Path:
    """Root of the Screenme install (folder that contains app/ and bin/)."""
    # When frozen (PyInstaller), use the executable directory.
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def bin_dir() -> Path:
    return project_root() / "bin"


def config_dir() -> Path:
    path = Path.home() / ".screenme"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_file() -> Path:
    return config_dir() / "settings.json"


def lock_file() -> Path:
    return config_dir() / "screenme.lock"


def log_file() -> Path:
    return config_dir() / "screenme.log"


def default_output_dir() -> Path:
    videos = Path.home() / "Videos" / "Screenme"
    videos.mkdir(parents=True, exist_ok=True)
    return videos


def default_standalone_screenshots_dir() -> Path:
    """
    Idle (non-recording) screenshots — intentionally outside the recording output folder.
    e.g. %USERPROFILE%\\Pictures\\Screenme
    """
    path = Path.home() / "Pictures" / "Screenme"
    path.mkdir(parents=True, exist_ok=True)
    return path


def temp_dir() -> Path:
    path = config_dir() / "temp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def clean_stale_temp_files(max_age_hours: float = 2.0) -> int:
    """
    Delete orphaned temp segments left by a previous crash.

    Segments older than *max_age_hours* are safe to remove because any
    active recording would have updated them within the last few seconds.
    Returns the number of files deleted.
    """
    import time
    td = temp_dir()
    deleted = 0
    cutoff = time.time() - max_age_hours * 3600
    for pattern in ("seg_*.mkv", "seg_*.wav", "mux_*.mp4", "mux_*.mkv", "concat_*.txt"):
        for p in td.glob(pattern):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    deleted += 1
            except Exception:
                pass
    return deleted
