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
