"""Persistent user settings."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from app.core.paths import config_file, default_output_dir

log = logging.getLogger("screenme.settings")


@dataclass
class Settings:
    # Capture
    monitor_index: int = 0  # 0 = primary / full virtual desktop for gdigrab offset
    capture_mode: str = "monitor"  # monitor | region | full_desktop
    region_x: int = 0
    region_y: int = 0
    region_w: int = 1920
    region_h: int = 1080
    show_cursor: bool = True
    framerate: int = 30
    resolution_mode: str = "native"  # native | 720p | 1080p | 1440p | 4k | custom
    custom_width: int = 1920
    custom_height: int = 1080

    # Video encode
    video_codec: str = "auto"  # auto | h264_nvenc | h264_qsv | h264_amf | libx264
    quality: str = "high"  # low | medium | high | ultra
    container: str = "mp4"  # mp4 | mkv
    bitrate_mode: str = "crf"  # crf | bitrate
    video_bitrate_kbps: int = 12000

    # Audio
    audio_mode: str = "both"  # none | mic | system | both
    mic_device: str = ""  # empty = default
    system_device: str = ""  # empty = auto (WASAPI loopback / Stereo Mix)
    mic_volume: float = 1.0  # 0.0 – 2.0
    system_volume: float = 1.0
    audio_bitrate_kbps: int = 192
    sample_rate: int = 48000
    mic_noise_reduction: bool = False  # Apply FFmpeg afftdn (AI noise reduction)

    # Output
    output_dir: str = field(default_factory=lambda: str(default_output_dir()))
    filename_pattern: str = "Screenme_%Y-%m-%d_%H-%M-%S"
    countdown_seconds: int = 3

    # Hotkeys (pynput-style strings)
    hotkey_start_stop: str = "<ctrl>+<shift>+r"
    hotkey_pause: str = "<ctrl>+<shift>+p"
    hotkey_cancel: str = "<ctrl>+<shift>+x"

    # UI
    overlay_opacity: float = 0.92
    always_on_top: bool = True
    minimize_to_tray: bool = True
    exclude_overlay_from_capture: bool = True

    # Advanced
    draw_mouse: bool = True
    rtbufsize: str = "256M"
    thread_queue_size: int = 512
    use_hardware_encode: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def sanitize(self) -> "Settings":
        """Coerce every field to a valid type/range so bad JSON can't crash the app."""
        d = Settings()

        def _int(name: str, lo: int, hi: int, even: bool = False) -> None:
            try:
                v = int(getattr(self, name))
            except (TypeError, ValueError):
                v = getattr(d, name)
            v = max(lo, min(hi, v))
            if even:
                v -= v % 2
            setattr(self, name, v)

        def _float(name: str, lo: float, hi: float) -> None:
            try:
                v = float(getattr(self, name))
            except (TypeError, ValueError):
                v = getattr(d, name)
            if v != v:  # NaN
                v = getattr(d, name)
            setattr(self, name, max(lo, min(hi, v)))

        def _choice(name: str, allowed) -> None:
            if getattr(self, name) not in allowed:
                setattr(self, name, getattr(d, name))

        def _bool(name: str) -> None:
            if not isinstance(getattr(self, name), bool):
                setattr(self, name, getattr(d, name))

        def _str(name: str) -> None:
            v = getattr(self, name)
            if not isinstance(v, str) or (not v.strip() and name not in ("mic_device", "system_device")):
                setattr(self, name, getattr(d, name))
            else:
                setattr(self, name, v.strip())

        _int("monitor_index", 0, 63)
        _int("region_x", -32768, 32768)
        _int("region_y", -32768, 32768)
        _int("region_w", 16, 16384)
        _int("region_h", 16, 16384)
        _int("framerate", 1, 120)
        _int("custom_width", 320, 7680, even=True)
        _int("custom_height", 240, 4320, even=True)
        _int("video_bitrate_kbps", 1000, 100000)
        _int("audio_bitrate_kbps", 64, 512)
        _int("countdown_seconds", 0, 15)
        _int("thread_queue_size", 64, 4096)
        _choice("capture_mode", ("monitor", "region", "full_desktop"))
        _choice("resolution_mode", tuple(RESOLUTION_PRESETS))
        _choice("quality", tuple(QUALITY_PRESETS))
        _choice("container", ("mp4", "mkv"))
        _choice("bitrate_mode", ("crf", "bitrate"))
        _choice("audio_mode", ("none", "mic", "system", "both"))
        _choice("sample_rate", (44100, 48000))
        _float("mic_volume", 0.0, 2.0)
        _float("system_volume", 0.0, 2.0)
        _float("overlay_opacity", 0.3, 1.0)
        for b in (
            "show_cursor", "mic_noise_reduction", "always_on_top", "minimize_to_tray",
            "exclude_overlay_from_capture", "draw_mouse", "use_hardware_encode",
        ):
            _bool(b)
        for s in (
            "video_codec", "mic_device", "system_device", "output_dir", "filename_pattern",
            "hotkey_start_stop", "hotkey_pause", "hotkey_cancel",
        ):
            _str(s)
        if not re.fullmatch(r"\d{1,5}[kKmMgG]?", self.rtbufsize or ""):
            self.rtbufsize = d.rtbufsize
        return self

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        known = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered).sanitize()

    def save(self, path: Path | None = None) -> None:
        path = path or config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write atomically: temp file → os.replace() so a crash mid-write
        # never leaves a half-written / corrupt settings.json.
        payload = json.dumps(self.to_dict(), indent=2)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(path.parent), prefix=".settings_tmp_", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, str(path))
        except Exception:
            # Clean up the orphaned temp file on failure
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        log.info("Settings saved to %s", path)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or config_file()
        if not path.exists():
            s = cls()
            s.save(path)
            return s
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("settings root is not an object")
            return cls.from_dict(data)
        except Exception as exc:
            log.warning("Failed to load settings (%s); using defaults", exc)
            try:
                os.replace(path, path.with_suffix(".json.corrupt"))
            except OSError:
                pass
            return cls()


# Quality → encoder-specific knobs
QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "low": {"crf": 28, "cq": 32, "x264_preset": "veryfast", "nvenc_preset": "p2", "scale_bitrate": 0.45},
    "medium": {"crf": 23, "cq": 26, "x264_preset": "faster", "nvenc_preset": "p4", "scale_bitrate": 0.7},
    "high": {"crf": 18, "cq": 21, "x264_preset": "fast", "nvenc_preset": "p5", "scale_bitrate": 1.0},
    "ultra": {"crf": 15, "cq": 17, "x264_preset": "medium", "nvenc_preset": "p6", "scale_bitrate": 1.4},
}

RESOLUTION_PRESETS: dict[str, tuple[int, int] | None] = {
    "native": None,
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "4k": (3840, 2160),
    "custom": None,
}
