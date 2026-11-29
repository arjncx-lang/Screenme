"""Locate FFmpeg and probe encoder capabilities."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.core.paths import bin_dir, project_root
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
    """Return ordered, deduplicated candidate locations for the FFmpeg binary."""
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        try:
            key = os.path.normcase(str(p.resolve(strict=False)))
        except OSError:
            key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    env = os.environ.get("SCREENME_FFMPEG") or os.environ.get("FFMPEG_PATH")
    if env:
        env_path = Path(env)
        if env_path.is_dir():
            _add(env_path / "ffmpeg.exe")
            _add(env_path / "ffmpeg")
        else:
            _add(env_path)

    root = project_root()
    bdir = bin_dir()
    _add(bdir / "ffmpeg.exe")
    _add(bdir / "ffmpeg")
    _add(root / "ffmpeg.exe")
    _add(bdir / "ffmpeg" / "bin" / "ffmpeg.exe")
    try:
        if bdir.is_dir():
            for nested in sorted(bdir.glob("*/bin/ffmpeg.exe")):
                _add(nested)
    except OSError:
        pass
    _add(root / "_internal" / "bin" / "ffmpeg.exe")

    # Fallback anchors in case working directory or launcher differs from project_root
    anchors: list[Path] = []
    for raw_anchor in (
        Path.cwd,
        lambda: Path(sys.executable).resolve().parent,
        lambda: Path(sys.argv[0]).resolve().parent if (sys.argv and sys.argv[0]) else None,
    ):
        try:
            resolved_anchor = raw_anchor()
            if resolved_anchor is not None:
                anchors.append(resolved_anchor)
        except OSError:
            pass
    for anchor in anchors:
        _add(anchor / "bin" / "ffmpeg.exe")
        _add(anchor / "ffmpeg.exe")

    which = shutil.which("ffmpeg")
    if which:
        _add(Path(which))

    _add(Path(r"C:\ffmpeg\bin\ffmpeg.exe"))
    for base in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")),
    ):
        if not base or str(base) == ".":
            continue
        _add(base / "ffmpeg" / "bin" / "ffmpeg.exe")
        _add(base / "FFmpeg" / "bin" / "ffmpeg.exe")
    return candidates


_CACHE_LOCK = threading.Lock()
_CACHED_INFO: FFmpegInfo | None = None
_HAS_CACHED_INFO = False
_LAST_PROBE_ERRORS: list[tuple[Path, str]] = []
_BG_PROBE_LOCK = threading.Lock()
_BG_PROBE_ACTIVE_KEY: str | None = None


def find_ffmpeg(force_refresh: bool = False) -> Path | None:
    if force_refresh:
        find_ffmpeg_info.cache_clear()
    info = find_ffmpeg_info()
    return info.path if info and info.ok else None


def last_ffmpeg_probe_error() -> tuple[Path, str] | None:
    """Return ``(path, reason)`` if an FFmpeg binary was found on disk yet failed to probe."""
    with _CACHE_LOCK:
        return _LAST_PROBE_ERRORS[0] if _LAST_PROBE_ERRORS else None


def ffmpeg_unavailable_message() -> tuple[str, str, str]:
    """Return ``(badge_text, dialog_title, dialog_body)`` explaining why FFmpeg is unavailable."""
    err = last_ffmpeg_probe_error()
    if err is not None:
        failed_path, reason = err
        return (
            "FFmpeg check failed — click Record to retry",
            "FFmpeg could not start",
            f"FFmpeg was found at:\n{failed_path}\n\n"
            f"But it failed to run:\n{reason}\n\n"
            "If antivirus / Windows Defender was still scanning it on first launch,\n"
            "click Record to retry or use Settings → Advanced → Re-probe encoders.",
        )
    return (
        "FFmpeg missing — click Record or Settings",
        "FFmpeg not found",
        "Screenme needs FFmpeg to record.\n\n"
        f"Copy ffmpeg.exe into:\n{bin_dir()}\n\n"
        "Download: https://www.gyan.dev/ffmpeg/builds/\n"
        "(essentials build is enough)",
    )


def _clear_mem_cache() -> None:
    global _CACHED_INFO, _HAS_CACHED_INFO, _LAST_PROBE_ERRORS
    with _CACHE_LOCK:
        _CACHED_INFO = None
        _HAS_CACHED_INFO = False
        _LAST_PROBE_ERRORS = []


def find_ffmpeg_info(probe_encoders: bool = False) -> FFmpegInfo | None:
    """Locate a working FFmpeg installation and return its probed capabilities.

    Successful results are cached in memory for speed; failures are **never**
    cached so transient antivirus/Defender locks or newly placed binaries recover
    automatically without restarting Screenme.

    When *probe_encoders* is False (default startup path), hardware encoder
    benchmarking runs quietly in a background thread after FFmpeg is verified,
    so the UI transitions to ``Ready`` in a single lightweight subprocess.
    """
    global _CACHED_INFO, _HAS_CACHED_INFO, _LAST_PROBE_ERRORS
    with _CACHE_LOCK:
        if _HAS_CACHED_INFO and _CACHED_INFO is not None and _CACHED_INFO.ok and not probe_encoders:
            return _CACHED_INFO

        errors: list[tuple[Path, str]] = []
        for path in _candidate_paths():
            try:
                if not path.is_file():
                    continue
                info = _probe(path, probe_encoders=probe_encoders)
                if info:
                    log.info("Using FFmpeg: %s (%s)", path, info.version)
                    log.info("Working video encoders: %s", info.working_encoders)
                    _CACHED_INFO = info
                    _HAS_CACHED_INFO = True
                    _LAST_PROBE_ERRORS = []
                    return info
                reason = "FFmpeg returned an unrecognized version output"
                log.warning("Probe failed for %s: %s", path, reason)
                errors.append((path, reason))
            except Exception as exc:
                reason = f"{exc.__class__.__name__}: {exc}"
                log.warning("Probe failed for %s: %s", path, reason)
                errors.append((path, reason))

        _LAST_PROBE_ERRORS = errors
        _CACHED_INFO = None
        _HAS_CACHED_INFO = False
        if errors:
            log.error(
                "FFmpeg file(s) exist but could not be started: %s",
                "; ".join(f"{p} -> {r}" for p, r in errors),
            )
        else:
            log.error("FFmpeg not found. Place ffmpeg.exe in %s or install system-wide.", bin_dir())
        return None


find_ffmpeg_info.cache_clear = _clear_mem_cache  # type: ignore[attr-defined]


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


def _run_with_retry(
    ffmpeg: Path,
    args: list[str],
    *,
    timeout: float = 25.0,
    retries: int = 2,
) -> tuple[int, str]:
    """Run an FFmpeg query, retrying brief AV/Defender locks or cold-start timeouts."""
    for attempt in range(retries + 1):
        try:
            return _run(ffmpeg, args, timeout=timeout)
        except (PermissionError, subprocess.TimeoutExpired, OSError) as exc:
            if attempt >= retries:
                raise
            log.warning(
                "FFmpeg %s attempt %d/%d failed (%s); retrying shortly",
                " ".join(args),
                attempt + 1,
                retries + 1,
                exc,
            )
            time.sleep(0.4 * (attempt + 1))
    raise AssertionError("unreachable")


# ── Encoder cache helpers ────────────────────────────────────────────────────

def _encoder_cache_path() -> Path:
    from app.core.paths import config_dir
    return config_dir() / "encoder_cache.json"


def _load_full_cache(path: Path, cpu_vendor: str) -> FFmpegInfo | None:
    """Return full cached FFmpegInfo when binary stat + CPU vendor match (0 subprocesses)."""
    import json

    try:
        p = _encoder_cache_path()
        if not p.exists():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        st = path.stat()
        resolved = str(path.resolve())
        if (
            data.get("size") == st.st_size
            and data.get("mtime_ns") == st.st_mtime_ns
            and data.get("cpu_vendor") == cpu_vendor
            and data.get("version")
            and isinstance(data.get("working_encoders"), list)
            and data["working_encoders"]
        ):
            log.info("FFmpeg full cache hit (%s): %s", data.get("key"), data["working_encoders"])
            info = FFmpegInfo(
                path=path,
                version=str(data["version"]),
                working_encoders=list(data["working_encoders"]),
                has_gdigrab=bool(data.get("has_gdigrab", False)),
                has_dshow=bool(data.get("has_dshow", False)),
                has_wasapi=bool(data.get("has_wasapi", False)),
                has_ddagrab=bool(data.get("has_ddagrab", False)),
            )
            if data.get("path") != resolved:
                # Folder moved/re-extracted with identical binary: refresh stored path quietly
                _save_encoder_cache(path, info, cpu_vendor)
            return info
    except Exception as exc:
        log.debug("Full FFmpeg cache load failed: %s", exc)
    return None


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


def _save_encoder_cache(
    path: Path,
    info: FFmpegInfo,
    cpu_vendor: str,
) -> None:
    """Persist full FFmpeg info + working encoders so repeat launches spawn 0 subprocesses."""
    import json
    try:
        p = _encoder_cache_path()
        st = path.stat()
        key = f"{info.version}_{cpu_vendor}"
        payload = {
            "key": key,
            "path": str(path.resolve()),
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "cpu_vendor": cpu_vendor,
            "version": info.version,
            "has_gdigrab": info.has_gdigrab,
            "has_dshow": info.has_dshow,
            "has_wasapi": info.has_wasapi,
            "has_ddagrab": info.has_ddagrab,
            "working_encoders": info.working_encoders,
        }
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        log.info("Encoder cache saved (%s): %s", key, info.working_encoders)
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


def _parse_version_from_banner(out: str) -> str | None:
    m = re.search(r"ffmpeg\s+version\s+(\S+)", out, re.IGNORECASE)
    if m:
        return m.group(1)
    low = out.lower()
    if "libavutil" in low or "configuration:" in low:
        return "installed"
    return None


def _parse_encoders(enc_out: str) -> set[str]:
    encoders: set[str] = set()
    for line in enc_out.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and len(parts[0]) >= 1 and parts[0][0] in "VASD":
            encoders.add(parts[1])
    return encoders


def _probe_encoders_list(path: Path) -> set[str]:
    try:
        _, enc_out = _run_with_retry(path, ["-hide_banner", "-encoders"], timeout=20.0, retries=1)
        return _parse_encoders(enc_out) or {"libx264"}
    except Exception as exc:
        log.warning("FFmpeg -encoders probe failed for %s (%s); defaulting to libx264", path, exc)
        return {"libx264"}


def _schedule_bg_encoder_probe(path: Path, info: FFmpegInfo, cpu_vendor: str) -> None:
    """Test hardware encoders quietly in a daemon thread after startup is already Ready."""
    global _BG_PROBE_ACTIVE_KEY
    cache_path = _encoder_cache_path()
    key = f"{path.resolve(strict=False)}|{info.version}_{cpu_vendor}"
    with _BG_PROBE_LOCK:
        if _BG_PROBE_ACTIVE_KEY == key:
            return
        _BG_PROBE_ACTIVE_KEY = key

    def _worker() -> None:
        global _BG_PROBE_ACTIVE_KEY
        try:
            if not path.is_file() or not cache_path.parent.exists():
                return
            encoders = _probe_encoders_list(path)
            working = _probe_working_encoders(path, encoders)
            with _CACHE_LOCK:
                info.encoders = encoders
                info.working_encoders = working
            if cache_path.parent.exists():
                _save_encoder_cache(path, info, cpu_vendor)
        except Exception as exc:
            log.debug("Background encoder probe failed: %s", exc)
        finally:
            with _BG_PROBE_LOCK:
                if _BG_PROBE_ACTIVE_KEY == key:
                    _BG_PROBE_ACTIVE_KEY = None

    threading.Thread(target=_worker, daemon=True, name="screenme-gpu-probe").start()


def _probe(path: Path, *, probe_encoders: bool = False) -> FFmpegInfo | None:
    from app.core.cpu_detect import get_cpu_vendor

    if path.stat().st_size == 0:
        raise RuntimeError("binary is 0 bytes (empty/incomplete file)")

    cpu_vendor = get_cpu_vendor()
    full_cached = _load_full_cache(path, cpu_vendor)
    if full_cached is not None and not probe_encoders:
        return full_cached

    # One subprocess check: `ffmpeg -devices` prints both the version banner
    # and the capture device list. Fall back to `-version` only if `-devices`
    # executed cleanly yet lacked a version banner.
    partial_probe = False
    dev_rc, dev_out = _run_with_retry(path, ["-devices"], timeout=35.0, retries=2)
    version = _parse_version_from_banner(dev_out)
    if not version:
        rc, ver_out = _run_with_retry(path, ["-hide_banner", "-version"], timeout=35.0, retries=0)
        version = _parse_version_from_banner(ver_out)
        if not version:
            raise RuntimeError(f"-version failed (exit={rc}): {ver_out.strip()[:160]!r}")

    if "Devices:" in dev_out and (dev_rc == 0 or "gdigrab" in dev_out):
        has_gdigrab = "gdigrab" in dev_out
        has_dshow = "dshow" in dev_out
        has_wasapi = re.search(r"\bwasapi\b", dev_out) is not None
        has_ddagrab = "ddagrab" in dev_out
    else:
        has_gdigrab = os.name == "nt"
        has_dshow = os.name == "nt"
        has_wasapi = os.name == "nt"
        has_ddagrab = False
        partial_probe = True

    info = FFmpegInfo(
        path=path,
        version=version,
        encoders={"libx264"},
        has_gdigrab=has_gdigrab,
        has_dshow=has_dshow,
        has_wasapi=has_wasapi,
        has_ddagrab=has_ddagrab,
    )

    cached = None if probe_encoders else _load_encoder_cache(version, cpu_vendor)
    if cached is not None:
        info.working_encoders = cached
        if not partial_probe:
            _save_encoder_cache(path, info, cpu_vendor)
    elif probe_encoders:
        info.encoders = _probe_encoders_list(path)
        info.working_encoders = _probe_working_encoders(path, info.encoders)
        if not partial_probe:
            _save_encoder_cache(path, info, cpu_vendor)
    else:
        # Mark Ready immediately with safe libx264; test GPU encoders quietly in background.
        info.working_encoders = ["libx264"]
        if not partial_probe:
            _schedule_bg_encoder_probe(path, info, cpu_vendor)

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
                    timeout=4,          # local HW encoders open quickly; don't stall on hung drivers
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
