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
from app.core.cpu_detect import preferred_hw_encoder_order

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


# ── Encoder cache helpers ────────────────────────────────────────────────────

def _encoder_cache_path() -> Path:
    from app.core.paths import config_dir
    return config_dir() / "encoder_cache.json"


def _load_encoder_cache(ffmpeg_version: str, cpu_vendor: str) -> list[str] | None:
    """Return cached working-encoder list if cache key matches, else None."""
    import json
    try:
        p = _encoder_cache_path()
        if not p.exists():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        key = f"{ffmpeg_version}_{cpu_vendor}"
        if data.get("key") == key:
            cached = data.get("working_encoders")
            if isinstance(cached, list) and cached:
                log.info("Encoder cache hit (%s): %s", key, cached)
                return cached
    except Exception as exc:
        log.debug("Encoder cache load failed: %s", exc)
    return None


def _save_encoder_cache(ffmpeg_version: str, cpu_vendor: str, working: list[str]) -> None:
    """Persist working encoder list so the next launch skips the slow probe."""
    import json
    try:
        p = _encoder_cache_path()
        key = f"{ffmpeg_version}_{cpu_vendor}"
        p.write_text(
            json.dumps({"key": key, "working_encoders": working}, indent=2),
            encoding="utf-8",
        )
        log.info("Encoder cache saved (%s): %s", key, working)
    except Exception as exc:
        log.debug("Encoder cache save failed: %s", exc)


def clear_encoder_cache() -> None:
    """Delete the on-disk encoder cache and clear the in-memory LRU cache.

    Call this before re-probing (e.g. after a GPU driver update or when the
    user explicitly requests a re-probe from Settings → Advanced).
    """
    try:
        p = _encoder_cache_path()
        if p.exists():
            p.unlink()
            log.info("Encoder cache deleted")
    except Exception as exc:
        log.debug("Could not delete encoder cache: %s", exc)
    find_ffmpeg_info.cache_clear()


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

    # Use persistent encoder cache to skip the slow per-encoder probe on repeat
    # launches. Cache is keyed by (FFmpeg version + CPU vendor) so it
    # auto-invalidates when FFmpeg or the GPU driver changes.
    from app.core.cpu_detect import get_cpu_vendor
    cpu_vendor = get_cpu_vendor()
    cached = _load_encoder_cache(version, cpu_vendor)
    if cached is not None:
        info.working_encoders = cached
    else:
        working = _probe_working_encoders(path, encoders)
        _save_encoder_cache(version, cpu_vendor, working)
        info.working_encoders = working

    return info


def _probe_working_encoders(ffmpeg: Path, available: set[str]) -> list[str]:
    """Actually try opening each encoder (NVENC often listed but driver-blocked).

    The probe order is determined by the CPU vendor detected at startup:
      Intel  → h264_qsv first  (Quick Sync)
      AMD    → h264_amf first  (AMF / VCE)
      Other  → h264_nvenc first (NVIDIA or unknown)

    All encoders are probed **in parallel** so total wait = slowest single
    probe rather than the sum.  Timeout reduced to 8 s — hardware encoders
    either initialise quickly or hang; 8 s is ample for a genuine driver.
    """
    order = preferred_hw_encoder_order()
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]

    def _try(name: str) -> bool:
        if name not in available and name != "libx264":
            return False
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
                    "color=c=black:s=256x256:d=0.1",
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
                    timeout=8,          # reduced from 20 s; parallel so no extra cost
                    creationflags=creation,
                )
                if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                    log.info("Encoder OK: %s", name)
                    return True
                log.info(
                    "Encoder unavailable: %s (%s)",
                    name,
                    (proc.stderr or "")[:200],
                )
                return False
        except Exception as exc:
            log.info("Encoder probe failed %s: %s", name, exc)
            return False

    # Run all probes concurrently — total wait = max(individual) not sum
    from concurrent.futures import ThreadPoolExecutor, as_completed
    results: dict[str, bool] = {}
    with ThreadPoolExecutor(max_workers=len(order), thread_name_prefix="enc-probe") as ex:
        futures = {ex.submit(_try, name): name for name in order}
        for future in as_completed(futures):
            results[futures[future]] = future.result()

    # Preserve the priority order defined by preferred_hw_encoder_order()
    working = [name for name in order if results.get(name)]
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
