"""Locate FFmpeg and probe encoder capabilities."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.core.paths import bin_dir

log = logging.getLogger("screenme.ffmpeg")


@dataclass
class FFmpegInfo:
    path: Path
    version: str = ""
    encoders: set[str] = field(default_factory=set)
    working_encoders: list[str] = field(default_factory=list)
    has_gdigrab: bool = False
    has_dshow: bool = False
    has_wasapi: bool = False
    has_ddagrab: bool = False

    @property
    def ok(self) -> bool:
        return self.path.is_file()


def _candidate_paths() -> list[Path]:
    candidates: list[Path] = []
    env = os.environ.get("SCREENME_FFMPEG") or os.environ.get("FFMPEG_PATH")
    if env:
        candidates.append(Path(env))

    candidates.append(bin_dir() / "ffmpeg.exe")
    candidates.append(bin_dir() / "ffmpeg")

    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which))

    for base in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")),
    ):
        if not base:
            continue
        candidates.extend(
            [
                base / "ffmpeg" / "bin" / "ffmpeg.exe",
                base / "FFmpeg" / "bin" / "ffmpeg.exe",
            ]
        )
    return candidates


def find_ffmpeg(force_refresh: bool = False) -> Path | None:
    if force_refresh:
        find_ffmpeg_info.cache_clear()
    info = find_ffmpeg_info()
    return info.path if info and info.ok else None


@lru_cache(maxsize=1)
def find_ffmpeg_info() -> FFmpegInfo | None:
    for path in _candidate_paths():
        try:
            if not path.is_file():
                continue
            info = _probe(path)
            if info:
                log.info("Using FFmpeg: %s (%s)", path, info.version)
                log.info("Working video encoders: %s", info.working_encoders)
                return info
        except Exception as exc:
            log.debug("Probe failed for %s: %s", path, exc)
    log.error("FFmpeg not found. Place ffmpeg.exe in %s or install system-wide.", bin_dir())
    return None


def _run(ffmpeg: Path, args: list[str], timeout: float = 25.0) -> tuple[int, str]:
    creation = 0
    if os.name == "nt":
        creation = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    proc = subprocess.run(
        [str(ffmpeg), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creation,
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    return proc.returncode, out


def _probe(path: Path) -> FFmpegInfo | None:
    code, out = _run(path, ["-hide_banner", "-version"])
    m = re.search(r"ffmpeg version\s+(\S+)", out)
    if not m:
        return None
    version = m.group(1)

    _, enc_out = _run(path, ["-hide_banner", "-encoders"])
    encoders: set[str] = set()
    for line in enc_out.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and len(parts[0]) >= 1:
            # flags column then name
            if parts[0][0] in "VASD":
                encoders.add(parts[1])

    _, dev_out = _run(path, ["-hide_banner", "-devices"])
    has_gdigrab = "gdigrab" in dev_out
    has_dshow = "dshow" in dev_out
    has_wasapi = re.search(r"\bwasapi\b", dev_out) is not None
    has_ddagrab = "ddagrab" in dev_out

    info = FFmpegInfo(
        path=path,
        version=version,
        encoders=encoders,
        has_gdigrab=has_gdigrab,
        has_dshow=has_dshow,
        has_wasapi=has_wasapi,
        has_ddagrab=has_ddagrab,
    )
    info.working_encoders = _probe_working_encoders(path, encoders)
    return info


def _probe_working_encoders(ffmpeg: Path, available: set[str]) -> list[str]:
    """Actually try opening each encoder (NVENC often listed but driver-blocked)."""
    order = ["h264_nvenc", "h264_qsv", "h264_amf", "libx264"]
    working: list[str] = []
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]

    for name in order:
        if name not in available and name != "libx264":
            continue
        # libx264 should always be tried last even if listing missed it
        try:
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "t.mp4"
                cmd = [
                    str(ffmpeg),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=128x128:d=0.1",
                    "-frames:v",
                    "1",
                    "-c:v",
                    name,
                    "-pix_fmt",
                    "yuv420p",
                ]
                if name == "h264_nvenc":
                    cmd += ["-preset", "p1", "-cq", "30"]
                elif name == "libx264":
                    cmd += ["-preset", "ultrafast", "-crf", "28"]
                elif name == "h264_qsv":
                    cmd += ["-global_quality", "28"]
                elif name == "h264_amf":
                    cmd += ["-quality", "speed"]
                cmd += ["-y", str(out)]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    creationflags=creation,
                )
                if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                    working.append(name)
                    log.info("Encoder OK: %s", name)
                else:
                    log.info(
                        "Encoder unavailable: %s (%s)",
                        name,
                        (proc.stderr or "")[:200],
                    )
        except Exception as exc:
            log.info("Encoder probe failed %s: %s", name, exc)

    if not working:
        working = ["libx264"]
    return working


def pick_video_encoder(preferred: str, use_hw: bool, info: FFmpegInfo | None) -> str:
    """Return a concrete encoder that was verified to open on this machine."""
    if info is None:
        return "libx264"

    working = info.working_encoders or ["libx264"]

    if preferred and preferred != "auto":
        if preferred in working:
            return preferred
        log.warning(
            "Preferred encoder %s not working here; using fallback from %s",
            preferred,
            working,
        )

    if use_hw:
        for name in working:
            return name
    if "libx264" in working:
        return "libx264"
    return working[0]


def encoder_label(name: str) -> str:
    labels = {
        "auto": "Auto (best available)",
        "h264_nvenc": "NVIDIA NVENC (GPU)",
        "h264_qsv": "Intel Quick Sync (GPU)",
        "h264_amf": "AMD AMF (GPU)",
        "libx264": "x264 CPU (software)",
    }
    return labels.get(name, name)
