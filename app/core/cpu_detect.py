"""CPU vendor detection – Intel / AMD / NVIDIA / unknown.

Used to prioritise the right hardware encoder order for FFmpeg:
  Intel  → h264_qsv   (Quick Sync)
  AMD    → h264_amf   (AMF / VCE)
  Other  → h264_nvenc (NVIDIA, or fall through to libx264)

Detection order (fast → slow):
  1. cpuid via platform.processor() string on Windows
  2. WMI Win32_Processor query (most reliable on Windows)
  3. /proc/cpuinfo on Linux
  4. Fallback: "unknown"
"""

from __future__ import annotations

import logging
import platform
import re
import subprocess

log = logging.getLogger("screenme.cpu")

# Cache so we only detect once per session
_VENDOR: str | None = None  # "intel" | "amd" | "nvidia" | "unknown"


def get_cpu_vendor() -> str:
    """Return lowercase CPU vendor string: 'intel', 'amd', or 'unknown'."""
    global _VENDOR
    if _VENDOR is not None:
        return _VENDOR

    _VENDOR = _detect_cpu_vendor()
    log.info("CPU vendor detected: %s", _VENDOR.upper())
    return _VENDOR


def _detect_cpu_vendor() -> str:
    # ── 1. platform.processor() – fast, works most of the time on Windows ──
    proc_str = platform.processor().lower()
    vendor = _parse_vendor(proc_str)
    if vendor != "unknown":
        return vendor

    # ── 2. Registry + WMI query (Windows only) ──
    if platform.system() == "Windows":
        vendor = _winreg_cpu_vendor()
        if vendor != "unknown":
            return vendor
        vendor = _wmi_cpu_vendor()
        if vendor != "unknown":
            return vendor

    # ── 3. /proc/cpuinfo (Linux) ──
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            content = f.read().lower()
        vendor = _parse_vendor(content)
        if vendor != "unknown":
            return vendor
    except OSError:
        pass

    return "unknown"


def _parse_vendor(text: str) -> str:
    """Infer vendor from a free-form string."""
    text = text.lower()
    if "genuineintel" in text or "intel" in text:
        return "intel"
    if "authenticamd" in text or "amd" in text:
        return "amd"
    return "unknown"


def _winreg_cpu_vendor() -> str:
    """Fast (<1ms) CPU vendor lookup via Windows Registry (no subprocess)."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            for value_name in ("VendorIdentifier", "ProcessorNameString"):
                try:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    vendor = _parse_vendor(str(val))
                    if vendor != "unknown":
                        return vendor
                except OSError:
                    continue
    except Exception as exc:
        log.debug("Registry CPU query failed: %s", exc)
    return "unknown"


def _wmi_cpu_vendor() -> str:
    """Query Win32_Processor via WMIC or PowerShell."""
    # Try WMIC first (always available on Windows 10/11)
    try:
        result = subprocess.run(
            ["wmic", "cpu", "get", "Name,Manufacturer", "/format:csv"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined]
        )
        output = result.stdout.lower()
        vendor = _parse_vendor(output)
        if vendor != "unknown":
            return vendor
    except Exception as exc:
        log.debug("WMIC CPU query failed: %s", exc)

    # Fallback: PowerShell Get-WmiObject
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-WmiObject Win32_Processor).Name",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined]
        )
        output = result.stdout.lower()
        return _parse_vendor(output)
    except Exception as exc:
        log.debug("PowerShell CPU query failed: %s", exc)

    return "unknown"


def preferred_hw_encoder_order() -> list[str]:
    """
    Return the hardware-encoder priority list based on the detected CPU vendor.

    NVIDIA GPUs can coexist with any CPU, so nvenc is always kept in the list;
    it's just de-prioritised when the CPU is Intel or AMD.
    """
    vendor = get_cpu_vendor()

    if vendor == "intel":
        return ["h264_qsv", "h264_nvenc", "h264_amf", "libx264"]
    if vendor == "amd":
        return ["h264_amf", "h264_nvenc", "h264_qsv", "libx264"]
    # Unknown / NVIDIA host – keep legacy NVENC-first order
    return ["h264_nvenc", "h264_qsv", "h264_amf", "libx264"]
