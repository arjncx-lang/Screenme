"""Screenme entry point."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Ensure project root is on sys.path when run as script
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _is_pid_alive(pid: int) -> bool:
    """Return True if *pid* is currently running."""
    if pid <= 0:
        return False
    import os

    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return exit_code.value == STILL_ACTIVE
        return True
    finally:
        kernel32.CloseHandle(handle)


def main() -> int:
    import os
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.core.hotkeys import HotkeyManager
    from app.core.logging_setup import setup_logging
    from app.core.paths import lock_file
    from app.core.settings import Settings
    from app.ui.icons import app_icon
    from app.ui.overlay import ControlOverlay
    from app.ui.styles import APP_STYLE

    setup_logging()
    log = logging.getLogger("screenme")
    log.info("Screenme starting")

    # ── Single-instance guard ────────────────────────────────────────────────
    _lock_path = lock_file()
    _lock_fd: int | None = None

    def _acquire_lock() -> int | None:
        fd = os.open(str(_lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        return fd

    def _release_lock() -> None:
        nonlocal _lock_fd
        if _lock_fd is not None:
            try:
                os.close(_lock_fd)
            except Exception:
                pass
            _lock_fd = None
        try:
            _lock_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _warn_already_running() -> int:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        _app_tmp = QApplication.instance() or QApplication([])
        QMessageBox.warning(
            None,
            "Screenme already running",
            "Another instance of Screenme is already running.\n\n"
            "Check the system tray or close the existing window first.",
        )
        return 1

    try:
        _lock_fd = _acquire_lock()
    except OSError:
        # Another instance is running (or a stale lock from a crash)
        _stale = False
        try:
            pid = int(_lock_path.read_text(encoding="utf-8").strip())
            _stale = not _is_pid_alive(pid)
        except Exception:
            _stale = True

        if not _stale:
            return _warn_already_running()

        log.warning("Stale lock file found (previous crash?); stealing lock")
        try:
            _lock_path.unlink(missing_ok=True)
            _lock_fd = _acquire_lock()
        except FileExistsError:
            # Another launching instance beat us to the lock
            return _warn_already_running()
        except OSError:
            pass

    try:
        # CPU vendor detection (may spawn WMI) and stale-temp cleanup run off
        # the startup path so the window appears immediately.
        def _background_init() -> None:
            try:
                from app.core.cpu_detect import get_cpu_vendor
                log.info("CPU vendor: %s", get_cpu_vendor().upper())
            except Exception:
                log.exception("CPU vendor detection failed")
            try:
                from app.core.paths import clean_stale_temp_files
                stale = clean_stale_temp_files()
                if stale:
                    log.info("Cleaned %d stale temp file(s) from a previous crash", stale)
            except Exception:
                log.exception("Stale temp cleanup failed")

        import threading
        threading.Thread(target=_background_init, name="startup-init", daemon=True).start()

        # Own taskbar/notification identity (and icon) instead of python.exe's
        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "Screenme.Recorder"
                )
            except Exception:
                pass

        # High-DPI
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )

        app = QApplication(sys.argv)
        app.setApplicationName("Screenme")
        app.setOrganizationName("Screenme")
        app.setQuitOnLastWindowClosed(False)
        app.setStyleSheet(APP_STYLE)
        app.setWindowIcon(app_icon())

        settings = Settings.load()
        overlay = ControlOverlay(settings)
        overlay.show()

        # Global hotkeys → queue into Qt main thread (reloaded live on Settings Save)
        hotkeys = HotkeyManager()

        def _invoke(fn):
            from PySide6.QtCore import QMetaObject, Qt as QtCoreQt

            QMetaObject.invokeMethod(overlay, fn, QtCoreQt.ConnectionType.QueuedConnection)

        def _apply_hotkeys(cur_settings: Settings) -> None:
            try:
                hotkeys.clear()
                hotkeys.register(cur_settings.hotkey_start_stop, lambda: _invoke("toggle_record"))
                hotkeys.register(cur_settings.hotkey_pause, lambda: _invoke("toggle_pause"))
                hotkeys.register(cur_settings.hotkey_cancel, lambda: _invoke("abort_record"))
                if not hotkeys.start():
                    log.warning("Hotkeys unavailable")
            except Exception:
                log.exception("Hotkey setup failed; continuing without hotkeys")

        _apply_hotkeys(settings)
        overlay.settings_changed.connect(_apply_hotkeys)

        def _cleanup():
            try:
                hotkeys.stop()
                if overlay.recorder.is_active():
                    overlay.recorder.force_abort()
            except Exception:
                log.exception("Cleanup error")
            finally:
                _release_lock()

        app.aboutToQuit.connect(_cleanup)

        code = app.exec()
        log.info("Screenme exit code %s", code)
        return int(code)
    finally:
        _release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
