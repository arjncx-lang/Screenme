"""Exclude a HWND from screen capture on Windows."""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("screenme.win_exclude")

WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def exclude_window_from_capture(hwnd: int, enable: bool = True) -> bool:
    """
    Hide window from Desktop Duplication / BitBlt / most screen recorders.
    Requires Windows 10 2004+ for WDA_EXCLUDEFROMCAPTURE.
    """
    if sys.platform != "win32":
        return False
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        affinity = WDA_EXCLUDEFROMCAPTURE if enable else WDA_NONE
        ok = user32.SetWindowDisplayAffinity(wintypes.HWND(int(hwnd)), affinity)
        if not ok:
            # Fallback older behaviour
            if enable:
                ok = user32.SetWindowDisplayAffinity(
                    wintypes.HWND(int(hwnd)), WDA_MONITOR
                )
        if ok:
            log.info(
                "SetWindowDisplayAffinity hwnd=%s enable=%s -> ok", hwnd, enable
            )
        else:
            err = ctypes.get_last_error()
            log.warning(
                "SetWindowDisplayAffinity failed hwnd=%s err=%s", hwnd, err
            )
        return bool(ok)
    except Exception as exc:
        log.exception("exclude_window_from_capture failed: %s", exc)
        return False


def get_qt_hwnd(widget) -> int:
    """Extract native HWND from a Qt widget."""
    try:
        # PySide6
        handle = widget.window().windowHandle()
        if handle is not None:
            return int(handle.winId())
    except Exception:
        pass
    try:
        return int(widget.winId())
    except Exception:
        return 0
