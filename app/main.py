"""Screenme entry point."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Ensure project root is on sys.path when run as script
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.core.hotkeys import HotkeyManager
    from app.core.logging_setup import setup_logging
    from app.core.settings import Settings
    from app.ui.overlay import ControlOverlay
    from app.ui.styles import APP_STYLE

    setup_logging()
    log = logging.getLogger("screenme")
    log.info("Screenme starting")

    # Detect CPU vendor early so FFmpeg picks the right GPU encoder
    from app.core.cpu_detect import get_cpu_vendor
    cpu_vendor = get_cpu_vendor()
    log.info("CPU vendor: %s", cpu_vendor.upper())

    # Clean up orphaned temp segments from previous crashes
    from app.core.paths import clean_stale_temp_files
    stale = clean_stale_temp_files()
    if stale:
        log.info("Cleaned %d stale temp file(s) from a previous crash", stale)

    # High-DPI
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("Screenme")
    app.setOrganizationName("Screenme")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLE)

    settings = Settings.load()
    overlay = ControlOverlay(settings)
    overlay.show()

    # Global hotkeys → queue into Qt main thread
    hotkeys = HotkeyManager()

    def _invoke(fn):
        from PySide6.QtCore import QMetaObject, Qt as QtCoreQt

        QMetaObject.invokeMethod(overlay, fn, QtCoreQt.ConnectionType.QueuedConnection)

    hotkeys.register(settings.hotkey_start_stop, lambda: _invoke("toggle_record"))
    hotkeys.register(settings.hotkey_pause, lambda: _invoke("toggle_pause"))
    hotkeys.register(settings.hotkey_cancel, lambda: _invoke("abort_record"))
    if not hotkeys.start():
        log.warning("Hotkeys unavailable")

    def _cleanup():
        hotkeys.stop()
        if overlay.recorder.is_active():
            overlay.recorder.force_abort()

    app.aboutToQuit.connect(_cleanup)

    # First-run FFmpeg notice
    from app.core.ffmpeg_finder import find_ffmpeg_info

    if find_ffmpeg_info() is None:
        QMessageBox.warning(
            overlay,
            "FFmpeg not found",
            "Screenme needs FFmpeg to record.\n\n"
            f"Copy ffmpeg.exe into:\n{_ROOT / 'bin'}\n\n"
            "Download: https://www.gyan.dev/ffmpeg/builds/\n"
            "(essentials build is enough)",
        )

    code = app.exec()
    log.info("Screenme exit code %s", code)
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
