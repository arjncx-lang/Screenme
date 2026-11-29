"""Transparent floating control bar (excluded from capture)."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.capture.recorder import RecorderState, RecorderStatus, ScreenRecorder
from app.capture.screenshot import capture_screenshot, default_screenshot_path
from app.core.ffmpeg_finder import ffmpeg_unavailable_message, find_ffmpeg_info
from app.core.paths import bin_dir
from app.core.settings import Settings
from app.ui.icons import app_icon, logo_pixmap
from app.ui.styles import OVERLAY_STYLE
from app.ui.win_exclude import exclude_window_from_capture, get_qt_hwnd

log = logging.getLogger("screenme.overlay")


def _fmt_time(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class ControlOverlay(QWidget):
    """Always-on-top translucent recorder controls."""

    request_quit = Signal()
    settings_changed = Signal(object)
    status_received = Signal(object)
    # (ok, message, path_str, error_str) — fired from worker threads
    screenshot_done = Signal(bool, str, str, str)
    # error text ("" = success) from background start / pause-resume workers
    start_finished = Signal(str)
    pause_finished = Signal(str)
    ffmpeg_probed = Signal(object, bool)  # (FFmpegInfo | None, warn_if_missing)

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.status_received.connect(self._apply_status)
        self.screenshot_done.connect(self._on_screenshot_done)
        self.start_finished.connect(self._on_start_finished)
        self.pause_finished.connect(self._on_pause_finished)
        self.ffmpeg_probed.connect(self._on_ffmpeg_probed)
        self.recorder = ScreenRecorder(settings, on_status=self._on_recorder_status)
        self._drag_pos: QPoint | None = None
        self._excluded = False
        self._tray: QSystemTrayIcon | None = None
        self._finalizing = False  # True while recorder.stop() runs in background
        self._prompting_save = False  # True while Save Recording dialog is open
        self._starting = False  # True while recorder.start() runs in background
        self._pause_busy = False  # True while pause/resume runs in background

        self.setObjectName("OverlayRoot")
        self.setWindowTitle("Screenme")
        self.setWindowIcon(app_icon())
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if settings.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(OVERLAY_STYLE)
        self.setMinimumWidth(560)
        self._shot_toast_timer: QTimer | None = None
        self._meta_restore: str = "Ready"
        self._shot_in_flight = 0  # parallel captures allowed; button never disabled

        self._build_ui()
        self._place_bottom_center()
        self._setup_tray()

        QApplication.instance().processEvents()
        self._apply_exclude()

        # Probe FFmpeg in background so the overlay appears immediately
        self.meta.setText("Checking FFmpeg…")
        self.btn_record.setEnabled(False)
        self._probe_ffmpeg_async(warn_if_missing=True)

    def _fixed_btn(self, btn: QPushButton, w: int, h: int = 30) -> QPushButton:
        btn.setMinimumSize(w, h)
        btn.setMaximumSize(w, h)
        btn.setFixedSize(w, h)
        btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        # Green confirmation strip (hidden until screenshot)
        self.shot_toast = QLabel("")
        self.shot_toast.setObjectName("ShotToast")
        self.shot_toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.shot_toast.setVisible(False)
        outer.addWidget(self.shot_toast)

        panel = QWidget()
        panel.setObjectName("OverlayRoot")
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        self.logo = QLabel()
        self.logo.setPixmap(logo_pixmap(26, self.devicePixelRatioF()))
        self.logo.setFixedSize(26, 26)
        self.logo.setToolTip("Screenme")
        layout.addWidget(self.logo)

        self.dot = QLabel("●")
        self.dot.setFixedWidth(16)
        self.dot.setStyleSheet("color:#666; font-size:16px;")
        layout.addWidget(self.dot)

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        text_col.setContentsMargins(0, 0, 4, 0)
        self.timer = QLabel("00:00")
        self.timer.setObjectName("Timer")
        self.timer.setMinimumWidth(64)
        self.meta = QLabel("Ready")
        self.meta.setObjectName("Meta")
        self.meta.setMinimumWidth(120)
        text_col.addWidget(self.timer)
        text_col.addWidget(self.meta)
        layout.addLayout(text_col, 1)

        # Fixed-size action buttons — no stretch/overlap
        self.btn_record = self._fixed_btn(QPushButton("Record"), 88)
        self.btn_record.setObjectName("RecordBtn")
        self.btn_record.setToolTip("Start / stop recording")
        self.btn_record.clicked.connect(self.toggle_record)
        layout.addWidget(self.btn_record)

        self.btn_pause = self._fixed_btn(QPushButton("Pause"), 72)
        self.btn_pause.setObjectName("ActionBtn")
        self.btn_pause.setEnabled(False)
        self.btn_pause.setToolTip("Pause / resume")
        self.btn_pause.clicked.connect(self.toggle_pause)
        layout.addWidget(self.btn_pause)

        self.btn_stop = self._fixed_btn(QPushButton("Stop"), 68)
        self.btn_stop.setObjectName("ActionBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("Stop and save")
        self.btn_stop.clicked.connect(self.stop_record)
        layout.addWidget(self.btn_stop)

        self.btn_shot = self._fixed_btn(QPushButton("📷"), 40)
        self.btn_shot.setObjectName("ShotBtn")
        self.btn_shot.setToolTip("Capture screenshot")
        self.btn_shot.clicked.connect(self.take_screenshot)
        layout.addWidget(self.btn_shot)

        self.btn_settings = self._fixed_btn(QPushButton("⚙"), 36)
        self.btn_settings.setObjectName("IconBtn")
        self.btn_settings.setToolTip("Settings")
        self.btn_settings.clicked.connect(self.open_settings)
        layout.addWidget(self.btn_settings)

        self.btn_folder = self._fixed_btn(QPushButton("📁"), 36)
        self.btn_folder.setObjectName("IconBtn")
        self.btn_folder.setToolTip("Open save folder")
        self.btn_folder.clicked.connect(self.open_output_folder)
        layout.addWidget(self.btn_folder)

        self.btn_close = self._fixed_btn(QPushButton("✕"), 36)
        self.btn_close.setObjectName("IconBtn")
        self.btn_close.setToolTip("Quit Screenme")
        self.btn_close.clicked.connect(self._quit_app)
        layout.addWidget(self.btn_close)

        outer.addWidget(panel)
        self.adjustSize()

    def _place_bottom_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + geo.height() - self.height() - 28
        self.move(x, y)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._tray = QSystemTrayIcon(self)
        self._tray.setToolTip("Screenme")
        self._tray.setIcon(app_icon())
        menu = QMenu()
        act_show = QAction("Show controls", self)
        act_show.triggered.connect(self.show)
        act_rec = QAction("Start / Stop", self)
        act_rec.triggered.connect(self.toggle_record)
        act_shot = QAction("Screenshot", self)
        act_shot.triggered.connect(self.take_screenshot)
        act_set = QAction("Settings", self)
        act_set.triggered.connect(self.open_settings)
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_rec)
        menu.addAction(act_shot)
        menu.addAction(act_set)
        menu.addSeparator()
        menu.addAction(act_quit)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show()
            self.raise_()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_exclude()

    def _apply_exclude(self) -> None:
        if not self.settings.exclude_overlay_from_capture:
            return
        hwnd = get_qt_hwnd(self)
        if hwnd:
            self._excluded = exclude_window_from_capture(hwnd, True)

    def _probe_ffmpeg_async(self, *, warn_if_missing: bool = False) -> None:
        def _worker() -> None:
            try:
                info = find_ffmpeg_info()
            except Exception:
                log.exception("Background FFmpeg probe failed unexpectedly")
                info = None
            self.ffmpeg_probed.emit(info, warn_if_missing)

        threading.Thread(target=_worker, daemon=True, name="screenme-ffprobe").start()

    @Slot(object, bool)
    def _on_ffmpeg_probed(self, info: object, warn_if_missing: bool) -> None:
        self._apply_ffmpeg_badge(info)
        if not info and warn_if_missing:
            _, title, body = ffmpeg_unavailable_message()
            QMessageBox.warning(self, title, body)

    def _apply_ffmpeg_badge(self, info: object) -> None:
        self.btn_shot.setEnabled(True)
        if not info:
            badge, _, _ = ffmpeg_unavailable_message()
            self.meta.setText(badge)
            if not (self.recorder.is_active() or self._starting or self._finalizing):
                self.btn_record.setEnabled(True)
        else:
            if not (self.recorder.is_active() or self._starting or self._finalizing):
                self.meta.setText("Ready")
                self.btn_record.setEnabled(True)

    def _refresh_ffmpeg_badge(self) -> None:
        self._apply_ffmpeg_badge(find_ffmpeg_info())

    def _reset_timer_ui(self) -> None:
        """Show 00:00 immediately — recording finished / ready for next."""
        self.timer.setText("00:00")

    # ── drag window ─────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None

    # ── recording actions ───────────────────────────────────────

    @Slot()
    def toggle_record(self) -> None:
        st = self.recorder.state
        if st in (RecorderState.IDLE, RecorderState.ERROR):
            self.start_record()
        elif st in (RecorderState.RECORDING, RecorderState.PAUSED, RecorderState.COUNTDOWN):
            self.stop_record()

    @Slot()
    def start_record(self) -> None:
        if self._finalizing or self._prompting_save or self._starting:
            return
        info = find_ffmpeg_info()
        if not info:
            # FFmpeg may have been added or finished AV scan since launch; retry cleanly
            self.meta.setText("Checking FFmpeg…")
            self.btn_record.setEnabled(False)
            QApplication.processEvents()
            find_ffmpeg_info.cache_clear()
            info = find_ffmpeg_info()
            self._apply_ffmpeg_badge(info)
        if not info:
            _, title, body = ffmpeg_unavailable_message()
            QMessageBox.critical(self, title, body)
            return

        self.recorder.settings = self.settings
        self._reset_timer_ui()
        self._starting = True
        self.btn_record.setEnabled(False)
        self.btn_settings.setEnabled(False)
        self.meta.setText("Starting…")

        def _worker() -> None:
            err = ""
            try:
                self.recorder.start()
            except Exception as exc:
                log.exception("start failed")
                err = str(exc) or exc.__class__.__name__
            self.start_finished.emit(err)

        threading.Thread(target=_worker, daemon=True, name="screenme-start").start()

    @Slot(str)
    def _on_start_finished(self, err: str) -> None:
        self._starting = False
        if not self._finalizing:
            self.btn_record.setEnabled(True)
        if not self.recorder.is_active():
            self.btn_settings.setEnabled(True)
        if err:
            self.meta.setText("Ready")
            QMessageBox.critical(self, "Cannot start", err)

    def _default_recording_name(self) -> str:
        from datetime import datetime

        now = datetime.now()
        pattern = (self.settings.filename_pattern or "").strip()
        if pattern:
            try:
                name = now.strftime(pattern).strip()
                if name:
                    return name
            except Exception:
                pass
        return now.strftime("recording_%Y-%m-%d_%H-%M-%S")

    @staticmethod
    def _strip_video_ext(name: str) -> str:
        for ext in (".mp4", ".mkv", ".mov", ".avi"):
            if name.lower().endswith(ext):
                return name[: -len(ext)]
        return name

    def _prompt_save_filename(self) -> tuple[str, bool]:
        """Ask the user for an output filename using a capture-excluded dialog."""
        default_name = self._default_recording_name()
        parent = self if self.isVisible() else None
        dlg = QInputDialog(parent)
        dlg.setWindowTitle("Save Recording")
        dlg.setLabelText("File name (without extension):")
        dlg.setTextValue(default_name)
        if self.settings.always_on_top:
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        # Show first so a native HWND exists, then exclude from screen capture
        dlg.show()
        if self.settings.exclude_overlay_from_capture:
            hwnd = get_qt_hwnd(dlg)
            if hwnd:
                exclude_window_from_capture(hwnd, True)
        dlg.raise_()
        dlg.activateWindow()

        ok = dlg.exec() == QInputDialog.DialogCode.Accepted
        raw = dlg.textValue() if ok else ""
        name = self._strip_video_ext((raw or "").strip() or default_name)
        return (name or default_name), ok

    @Slot()
    def stop_record(self) -> None:
        """Stop the active recording without blocking the UI.

        1. If still in countdown, cancel countdown immediately (no save prompt).
        2. Ask the user for a filename (on the main thread, before stopping).
        3. If the user cancels the dialog, keep recording.
        4. Otherwise hand the name to recorder.stop() running in a daemon thread.
        """
        if self._finalizing or self._prompting_save:
            return  # Already stopping or prompting — ignore double-click / hotkey race

        st = self.recorder.state
        if st == RecorderState.COUNTDOWN:
            self.recorder.cancel_countdown()
            self._reset_timer_ui()
            return
        if st not in (RecorderState.RECORDING, RecorderState.PAUSED):
            return

        # ── ask for the output filename ──────────────────────────────────────
        self._prompting_save = True
        try:
            name, ok = self._prompt_save_filename()
        finally:
            self._prompting_save = False
        if not ok:
            # User pressed Cancel → keep recording
            return
        # Re-check state in case recording errored/ended while the dialog was open
        if self.recorder.state not in (RecorderState.RECORDING, RecorderState.PAUSED):
            return

        self._finalizing = True
        self._reset_timer_ui()
        self.meta.setText("Finalizing…")
        self.btn_record.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)
        # Buttons are re-enabled by _apply_status when the recorder reaches
        # IDLE or ERROR state (called via the status_received signal).

        def _worker() -> None:
            try:
                self.recorder.stop(custom_name=name)
            except Exception as exc:
                log.exception("stop worker failed")
                # Manufacture an ERROR status so _apply_status can recover the UI
                from app.capture.recorder import RecorderStatus, RecorderState
                self.status_received.emit(
                    RecorderStatus(state=RecorderState.ERROR, error=str(exc))
                )

        threading.Thread(target=_worker, daemon=True, name="screenme-stop").start()

    @Slot()
    def toggle_pause(self) -> None:
        if self._pause_busy or self._finalizing or self._starting:
            return
        st = self.recorder.state
        if st not in (RecorderState.RECORDING, RecorderState.PAUSED):
            return
        self._pause_busy = True
        self.btn_pause.setEnabled(False)

        def _worker() -> None:
            err = ""
            try:
                if st == RecorderState.RECORDING:
                    self.recorder.pause()
                else:
                    self.recorder.resume()
            except Exception as exc:
                log.exception("pause/resume failed")
                err = str(exc) or exc.__class__.__name__
            self.pause_finished.emit(err)

        threading.Thread(target=_worker, daemon=True, name="screenme-pause").start()

    @Slot(str)
    def _on_pause_finished(self, err: str) -> None:
        self._pause_busy = False
        if self.recorder.state in (RecorderState.RECORDING, RecorderState.PAUSED):
            self.btn_pause.setEnabled(True)
        if err:
            QMessageBox.warning(self, "Pause / resume failed", err)

    @Slot()
    def abort_record(self) -> None:
        if self._finalizing or self._prompting_save or self._starting:
            return
        self.recorder.force_abort()
        self._reset_timer_ui()
        self.meta.setText("Aborted")
        self.btn_record.setText("Record")
        self.btn_record.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)

    @Slot()
    def take_screenshot(self) -> None:
        """
        Instant tap response. Capture runs in a background thread so the 📷
        button is never disabled — safe for rapid multi-shot during live share.
        While recording → step_1, step_2, … in session folder.
        Idle → Pictures\\Screenme.
        """
        # Always keep button usable
        self.btn_shot.setEnabled(True)
        self.btn_shot.setText("📷")

        recording = self.recorder.is_active() and self.recorder.session_dir is not None
        session = self.recorder.session_dir if recording else None
        settings = self.settings

        # Reserve path / step number on UI thread (instant, thread-safe counter)
        try:
            dest = default_screenshot_path(
                settings,
                session,
                recording_active=bool(recording),
            )
        except Exception as exc:
            log.exception("screenshot path failed")
            self._update_shot_status(f"Screenshot failed: {exc}", ok=False)
            return

        if recording and dest.stem.startswith("step_"):
            step = dest.stem.replace("step_", "", 1)
            pending_msg = f"Screenshot taken · Step {step}"
        else:
            pending_msg = f"Screenshot taken · {dest.name}"

        # Immediate feedback on every tap (before encode finishes)
        self._shot_in_flight += 1
        self._update_shot_status(pending_msg, ok=True)

        def _worker():
            try:
                # Overwrite placeholder with real PNG
                path = capture_screenshot(settings, dest)
                self.screenshot_done.emit(True, pending_msg, str(path), "")
            except Exception as exc:
                log.exception("screenshot worker failed")
                # Remove empty placeholder if capture failed
                try:
                    if dest.is_file() and dest.stat().st_size < 100:
                        dest.unlink(missing_ok=True)
                except Exception:
                    pass
                self.screenshot_done.emit(False, "", str(dest), str(exc))

        threading.Thread(target=_worker, daemon=True, name="screenme-shot").start()

    @Slot(bool, str, str, str)
    def _on_screenshot_done(self, ok: bool, message: str, path_str: str, error: str) -> None:
        self._shot_in_flight = max(0, self._shot_in_flight - 1)
        # Button never blocked
        self.btn_shot.setEnabled(True)
        self.btn_shot.setText("📷")
        if ok:
            # Refresh confirmation (step already shown on tap; confirm saved)
            self._update_shot_status(message, ok=True)
        else:
            self._update_shot_status(f"Screenshot failed: {error}", ok=False)

    def _update_shot_status(self, message: str, *, ok: bool = True) -> None:
        """Update status line + toast; never disables the shot button."""
        color = "#81c784" if ok else "#ef9a9a"
        self.meta.setText(message)
        self.meta.setStyleSheet(f"color:{color}; font-size:11px; font-weight:600;")

        self.shot_toast.setText(f"{'✓' if ok else '✗'}  {message}")
        self.shot_toast.setVisible(True)
        if not ok:
            self.shot_toast.setStyleSheet(
                "color:#fff; background-color:rgba(183,28,28,230); border-radius:8px; "
                "padding:6px 12px; font-size:12px; font-weight:600;"
            )
        else:
            self.shot_toast.setStyleSheet("")  # use #ShotToast from stylesheet

        # Tiny non-blocking flash on the camera icon (text stays 📷, still clickable)
        self.btn_shot.setProperty("flash", "true" if ok else "false")
        self.btn_shot.style().unpolish(self.btn_shot)
        self.btn_shot.style().polish(self.btn_shot)
        QTimer.singleShot(120, self._end_shot_flash)

        # Auto-hide toast after idle; restart timer on every new shot
        if self._shot_toast_timer is not None:
            self._shot_toast_timer.stop()
        self._shot_toast_timer = QTimer(self)
        self._shot_toast_timer.setSingleShot(True)
        self._shot_toast_timer.timeout.connect(self._clear_screenshot_feedback)
        self._shot_toast_timer.start(1800)

    def _end_shot_flash(self) -> None:
        self.btn_shot.setProperty("flash", "false")
        self.btn_shot.setText("📷")
        self.btn_shot.setEnabled(True)
        self.btn_shot.style().unpolish(self.btn_shot)
        self.btn_shot.style().polish(self.btn_shot)

    def _clear_screenshot_feedback(self) -> None:
        # Only hide toast if nothing is mid-flight
        if self._shot_in_flight > 0:
            return
        self.shot_toast.setVisible(False)
        self.btn_shot.setEnabled(True)
        self.btn_shot.setText("📷")
        self.btn_shot.setProperty("flash", "false")
        self.btn_shot.style().unpolish(self.btn_shot)
        self.btn_shot.style().polish(self.btn_shot)
        self.meta.setStyleSheet("")
        if self.meta.text().startswith("Screenshot taken") or self.meta.text().startswith("Screenshot failed"):
            st = self.recorder.state
            if st == RecorderState.RECORDING:
                self.meta.setText("Recording")
            elif st == RecorderState.PAUSED:
                self.meta.setText("Paused")
            elif st in (RecorderState.IDLE, RecorderState.ERROR):
                self.meta.setText("Ready")
            else:
                self.meta.setText(self._meta_restore)

    def _on_recorder_status(self, status: RecorderStatus) -> None:
        self.status_received.emit(status)

    @Slot(object)
    def _apply_status(self, status: object) -> None:
        if not isinstance(status, RecorderStatus):
            return
        st = status.state

        # Always force 00:00 once stopped / idle / error after a stop
        if st in (RecorderState.IDLE, RecorderState.ERROR, RecorderState.STOPPING):
            if st == RecorderState.STOPPING:
                self.timer.setText("00:00")
            elif st in (RecorderState.IDLE, RecorderState.ERROR):
                self.timer.setText("00:00")
        else:
            self.timer.setText(_fmt_time(status.elapsed_sec))

        if st == RecorderState.RECORDING:
            self.dot.setStyleSheet("color:#ff3b30; font-size:16px;")
            self.btn_record.setText("● Rec")
            self.btn_record.setProperty("recording", "true")
            self.btn_record.style().unpolish(self.btn_record)
            self.btn_record.style().polish(self.btn_record)
            self.btn_pause.setEnabled(True)
            self.btn_pause.setText("Pause")
            self.btn_stop.setEnabled(True)
            self.btn_settings.setEnabled(False)
            # Don't overwrite screenshot confirmation while toast is up
            if not self.shot_toast.isVisible():
                fps = status.fps
                target_fps = max(1, int(self.settings.framerate))
                fps_str = f" · {fps:.0f} fps" if fps else ""
                enc = f" · {status.encoder}" if status.encoder else ""
                self.meta.setText(f"Recording{fps_str}{enc}")
                # Low-FPS warning: turn dot orange when FPS drops >30% below target
                if fps and fps < target_fps * 0.70:
                    self.dot.setStyleSheet("color:#ffb300; font-size:16px;")
                    self.meta.setText(
                        f"Recording ⚠ {fps:.0f}/{target_fps} fps (system overloaded?){enc}"
                    )
                else:
                    self.dot.setStyleSheet("color:#ff3b30; font-size:16px;")
        elif st == RecorderState.PAUSED:
            self.dot.setStyleSheet("color:#ffb300; font-size:16px;")
            self.btn_record.setText("Paused")
            self.btn_pause.setEnabled(True)
            self.btn_pause.setText("Resume")
            self.btn_stop.setEnabled(True)
            self.btn_settings.setEnabled(False)
            if not self.shot_toast.isVisible():
                self.meta.setText("Paused")
        elif st == RecorderState.COUNTDOWN:
            self.dot.setStyleSheet("color:#1e88e5; font-size:16px;")
            self.btn_record.setText("Cancel")
            self.btn_pause.setEnabled(False)
            self.btn_stop.setEnabled(True)
            self.btn_settings.setEnabled(False)
            self.meta.setText(status.message or "Countdown")
        elif st == RecorderState.STOPPING:
            self.timer.setText("00:00")
            self.meta.setText(status.message or "Finalizing…")
            self.btn_record.setEnabled(False)
            self.btn_pause.setEnabled(False)
            self.btn_stop.setEnabled(False)
            self.btn_settings.setEnabled(False)
        elif st == RecorderState.ERROR:
            self.timer.setText("00:00")
            self.dot.setStyleSheet("color:#ff5252; font-size:16px;")
            self.btn_record.setText("Record")
            self.btn_record.setProperty("recording", "false")
            self.btn_record.style().unpolish(self.btn_record)
            self.btn_record.style().polish(self.btn_record)
            self.btn_record.setEnabled(True)
            self.btn_pause.setEnabled(False)
            self.btn_stop.setEnabled(False)
            self.btn_settings.setEnabled(True)
            self.meta.setText(status.error or "Error")
            if self._finalizing:
                self._finalizing = False  # unblock future stop attempts
            if status.error:
                QMessageBox.warning(self, "Recording error", status.error)
        else:  # IDLE
            self.timer.setText("00:00")
            self.dot.setStyleSheet("color:#666; font-size:16px;")
            self.btn_record.setText("Record")
            self.btn_record.setProperty("recording", "false")
            self.btn_record.style().unpolish(self.btn_record)
            self.btn_record.style().polish(self.btn_record)
            self.btn_record.setEnabled(True)
            self.btn_pause.setEnabled(False)
            self.btn_pause.setText("Pause")
            self.btn_stop.setEnabled(False)
            self.btn_settings.setEnabled(True)
            # Show tray notification on save (manual Stop or auto-stop on low disk)
            was_finalizing = self._finalizing
            self._finalizing = False
            if (was_finalizing or status.message.startswith("Saved")) and status.output_path and self._tray:
                path = Path(status.output_path)
                self._tray.showMessage(
                    "Screenme",
                    f"Recording saved:\n{path.parent}\n{path.name}",
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
            if status.message:
                self.meta.setText(status.message)
            else:
                self._refresh_ffmpeg_badge()

    @Slot()
    def open_settings(self) -> None:
        if (
            self._starting
            or self._finalizing
            or self._pause_busy
            or self.recorder.is_active()
        ):
            return
        from app.ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.settings, self)
        if dlg.exec():
            self.settings = dlg.settings
            self.recorder.settings = self.settings
            self.setWindowFlag(
                Qt.WindowType.WindowStaysOnTopHint,
                bool(self.settings.always_on_top),
            )
            self.show()
            self._apply_exclude()
            self._refresh_ffmpeg_badge()
            self.settings_changed.emit(self.settings)
            # Persist immediately so changes survive a crash before next manual save
            try:
                self.settings.save()
            except Exception as exc:
                log.warning("Settings auto-save failed: %s", exc)
        else:
            self._refresh_ffmpeg_badge()

    @Slot()
    def open_output_folder(self) -> None:
        # Prefer last/active session folder if present
        path = self.recorder.session_dir or Path(self.settings.output_dir)
        path = Path(path)
        if not path.exists():
            path = Path(self.settings.output_dir)
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))  # noqa: S606
        except OSError as exc:
            log.warning("Cannot open folder %s: %s", path, exc)
            QMessageBox.warning(
                self, "Cannot open folder",
                f"Could not open:\n{path}\n\n{exc}"
            )

    def _confirm_and_stop_before_quit(self) -> bool:
        """Handle active/finalizing recordings cleanly before closing or quitting."""
        if self._finalizing or self.recorder.state == RecorderState.STOPPING:
            QMessageBox.information(
                self,
                "Finalizing",
                "Still saving the current recording — please wait a moment.",
            )
            return False
        if self.recorder.state == RecorderState.COUNTDOWN:
            self.recorder.cancel_countdown()
            return True
        if self.recorder.is_active():
            ans = QMessageBox.question(
                self,
                "Quit Screenme",
                "A recording is in progress. Stop and save before quitting?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if ans == QMessageBox.StandardButton.Cancel:
                return False
            if ans == QMessageBox.StandardButton.Yes:
                name, _ok = self._prompt_save_filename()
                try:
                    self.recorder.stop(custom_name=name)
                except Exception:
                    pass
            else:
                self.recorder.force_abort()
        return True

    def _quit_app(self) -> None:
        if not self._confirm_and_stop_before_quit():
            return
        self.request_quit.emit()
        QApplication.instance().quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.settings.minimize_to_tray and self._tray and self._tray.isVisible():
            event.ignore()
            self.hide()
            self._tray.showMessage(
                "Screenme",
                "Still running in the tray. Right-click the icon to quit.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            return
        if not self._confirm_and_stop_before_quit():
            event.ignore()
            return
        self.request_quit.emit()
        event.accept()
        QApplication.instance().quit()
