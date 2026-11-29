"""Display and audio device discovery (Windows)."""

from __future__ import annotations

import logging
import os
import re
import subprocess
from dataclasses import dataclass

from app.core.ffmpeg_finder import find_ffmpeg, find_ffmpeg_info

log = logging.getLogger("screenme.devices")


@dataclass
class MonitorInfo:
    index: int
    name: str
    x: int
    y: int
    width: int
    height: int
    is_primary: bool = False

    @property
    def label(self) -> str:
        primary = " (Primary)" if self.is_primary else ""
        return f"{self.name} — {self.width}x{self.height}{primary}"


@dataclass
class AudioDevice:
    name: str
    kind: str  # mic | system | other
    backend: str  # dshow | wasapi | sounddevice
    is_default: bool = False
    is_loopback: bool = False

    @property
    def label(self) -> str:
        tags = []
        if self.is_default:
            tags.append("default")
        if self.is_loopback:
            tags.append("loopback")
        tag = f" [{', '.join(tags)}]" if tags else ""
        return f"{self.name}{tag}"


def list_monitors() -> list[MonitorInfo]:
    """Enumerate monitors via Win32; fallback to a single full-screen entry."""
    monitors: list[MonitorInfo] = []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        monitors_raw: list[tuple] = []

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        MonitorEnumProc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        MONITORINFOF_PRIMARY = 1

        def _callback(hmon, hdc, lprect, lparam):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                monitors_raw.append(
                    (
                        info.szDevice,
                        r.left,
                        r.top,
                        r.right - r.left,
                        r.bottom - r.top,
                        bool(info.dwFlags & MONITORINFOF_PRIMARY),
                    )
                )
            return True

        user32.EnumDisplayMonitors(0, 0, MonitorEnumProc(_callback), 0)

        # Sort primary first, then by x
        monitors_raw.sort(key=lambda m: (not m[5], m[1], m[2]))
        for i, (name, x, y, w, h, primary) in enumerate(monitors_raw):
            pretty = name.strip("\\.") or f"Display {i + 1}"
            pretty = pretty.replace("\\\\.\\", "")
            monitors.append(
                MonitorInfo(
                    index=i,
                    name=pretty or f"Monitor {i + 1}",
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    is_primary=primary,
                )
            )
    except Exception as exc:
        log.warning("Monitor enum failed: %s", exc)

    if not monitors:
        # Fallback: virtual screen
        try:
            import ctypes

            user32 = ctypes.windll.user32
            w = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
            h = user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
            x = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            y = user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            if w <= 0 or h <= 0:
                w = user32.GetSystemMetrics(0)
                h = user32.GetSystemMetrics(1)
                x = y = 0
        except Exception:
            w, h, x, y = 1920, 1080, 0, 0
        monitors.append(
            MonitorInfo(0, "Primary Display", x, y, w, h, is_primary=True)
        )
    return monitors


def virtual_desktop_size() -> tuple[int, int, int, int]:
    """Return (x, y, width, height) of the full virtual desktop."""
    mons = list_monitors()
    if not mons:
        return 0, 0, 1920, 1080
    left = min(m.x for m in mons)
    top = min(m.y for m in mons)
    right = max(m.x + m.width for m in mons)
    bottom = max(m.y + m.height for m in mons)
    return left, top, right - left, bottom - top


def _run_ffmpeg_list(args: list[str]) -> str:
    ff = find_ffmpeg()
    if not ff:
        return ""
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]
    try:
        proc = subprocess.run(
            [str(ff), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            creationflags=creation,
        )
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception as exc:
        log.warning("ffmpeg device list failed: %s", exc)
        return ""


def list_dshow_audio_devices() -> list[AudioDevice]:
    """Parse `ffmpeg -list_devices true -f dshow -i dummy` audio section."""
    out = _run_ffmpeg_list(
        ["-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
    )
    devices: list[AudioDevice] = []
    in_audio = False
    # Lines like: [dshow @ ...]  "Microphone (Realtek Audio)"
    # Alternative DirectShow:  "Microphone (...)" (audio)
    pattern = re.compile(r'"([^"]+)"(?:\s+\(audio\))?', re.I)
    for line in out.splitlines():
        low = line.lower()
        if "directshow audio" in low or "dshow audio" in low:
            in_audio = True
            continue
        if "directshow video" in low or "dshow video" in low:
            in_audio = False
            continue
        if not in_audio and "audio" not in low and '"' not in line:
            continue
        # Only accept lines that look like device names after we saw audio header,
        # or lines explicitly marked (audio)
        if "(video)" in low:
            continue
        if in_audio or "(audio)" in low:
            m = pattern.search(line)
            if not m:
                continue
            name = m.group(1).strip()
            if not name or name.lower() in {"dummy", "none"}:
                continue
            if any(d.name == name for d in devices):
                continue
            loopback = _looks_like_system_capture(name)
            kind = "system" if loopback else "mic"
            devices.append(
                AudioDevice(
                    name=name,
                    kind=kind,
                    backend="dshow",
                    is_loopback=loopback,
                )
            )
    return devices


def _looks_like_system_capture(name: str) -> bool:
    n = name.lower()
    keys = (
        "stereo mix",
        "what u hear",
        "wave out",
        "loopback",
        "mix",
        "cable output",
        "vb-audio",
        "voicemeeter",
        "virtual cable",
    )
    return any(k in n for k in keys)


def list_wasapi_devices() -> list[AudioDevice]:
    """Best-effort WASAPI device names via FFmpeg (if built with wasapi)."""
    info = find_ffmpeg_info()
    if not info or not info.has_wasapi:
        return []
    # FFmpeg does not always list wasapi cleanly; try sounddevice hostapi mapping
    return []


def list_sounddevice_inputs() -> list[AudioDevice]:
    devices: list[AudioDevice] = []
    try:
        import sounddevice as sd

        hostapis = sd.query_hostapis()
        default_in = sd.default.device[0] if sd.default.device else None
        for i, dev in enumerate(sd.query_devices()):
            if dev["max_input_channels"] <= 0:
                continue
            name = str(dev["name"]).strip()
            host = ""
            try:
                host = str(hostapis[dev["hostapi"]]["name"])
            except Exception:
                host = ""
            loopback = _looks_like_system_capture(name) or "loopback" in name.lower()
            devices.append(
                AudioDevice(
                    name=name,
                    kind="system" if loopback else "mic",
                    backend=f"sounddevice:{host}",
                    is_default=(i == default_in),
                    is_loopback=loopback,
                )
            )
    except Exception as exc:
        log.warning("sounddevice listing failed: %s", exc)
    return devices


def list_mic_devices() -> list[AudioDevice]:
    """Devices suitable for microphone capture (DirectShow preferred for FFmpeg)."""
    dshow = [d for d in list_dshow_audio_devices() if d.kind == "mic"]
    if dshow:
        # Mark first as default-ish
        dshow[0].is_default = True
        return dshow
    # Fallback labels from sounddevice (may still map to dshow by name)
    return [d for d in list_sounddevice_inputs() if d.kind == "mic"]


def list_system_audio_devices() -> list[AudioDevice]:
    """Devices that can capture system / loopback audio."""
    found: list[AudioDevice] = []
    for d in list_dshow_audio_devices():
        if d.kind == "system" or d.is_loopback:
            found.append(d)

    # Always offer WASAPI loopback synthetic entries for common endpoints
    # FFmpeg wasapi can open output devices for loopback on supported builds.
    try:
        import sounddevice as sd

        for dev in sd.query_devices():
            if dev["max_output_channels"] <= 0:
                continue
            name = str(dev["name"]).strip()
            # Avoid duplicates
            if any(f.name == name for f in found):
                continue
            # Prefer wasapi host
            host = ""
            try:
                host = str(sd.query_hostapis()[dev["hostapi"]]["name"])
            except Exception:
                pass
            if "wasapi" not in host.lower() and host:
                continue
            found.append(
                AudioDevice(
                    name=name,
                    kind="system",
                    backend="wasapi",
                    is_loopback=True,
                )
            )
    except Exception as exc:
        log.debug("wasapi system list: %s", exc)

    if not found:
        # Placeholder so UI can still show "Auto"
        found.append(
            AudioDevice(
                name="auto",
                kind="system",
                backend="auto",
                is_default=True,
                is_loopback=True,
            )
        )
    else:
        found[0].is_default = True
    return found


def resolve_capture_geometry(
    capture_mode: str,
    monitor_index: int,
    region: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Return (offset_x, offset_y, width, height) for gdigrab."""
    if capture_mode == "region" and region:
        x, y, w, h = region
        # Clamp into the virtual desktop; gdigrab fails on out-of-range regions
        # (e.g. a monitor was unplugged since the region was saved).
        vx, vy, vw, vh = virtual_desktop_size()
        x = max(vx, min(int(x), vx + vw - 2))
        y = max(vy, min(int(y), vy + vh - 2))
        w = min(int(w), vx + vw - x)
        h = min(int(h), vy + vh - y)
        # gdigrab requires even dimensions for yuv420p
        w -= w % 2
        h -= h % 2
        return x, y, max(w, 2), max(h, 2)

    if capture_mode == "full_desktop":
        x, y, w, h = virtual_desktop_size()
        w -= w % 2
        h -= h % 2
        return x, y, max(w, 2), max(h, 2)

    mons = list_monitors()
    if not mons:
        return 0, 0, 1920, 1080
    idx = max(0, min(monitor_index, len(mons) - 1))
    m = mons[idx]
    w = m.width - (m.width % 2)
    h = m.height - (m.height % 2)
    return m.x, m.y, max(w, 2), max(h, 2)
