"""Full settings dialog for Screenme."""

from __future__ import annotations

import copy
import os
import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.capture.devices import list_monitors
from app.core.ffmpeg_finder import encoder_label, find_ffmpeg_info, last_ffmpeg_probe_error
from app.core.hotkeys import validate_hotkey
from app.core.settings import Settings
from app.ui.region_select import RegionSelector


class SettingsDialog(QDialog):
    audio_devices_ready = Signal(list, list)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Screenme Settings")
        self.setMinimumSize(560, 640)
        # Work on a copy so Cancel (or a region pick) never mutates live settings
        self.settings = copy.deepcopy(settings)
        self._region_selector: RegionSelector | None = None
        self._audio_scanning = False
        self.audio_devices_ready.connect(self._on_audio_devices_ready)

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        tabs.addTab(self._build_capture_tab(), "Capture")
        tabs.addTab(self._build_video_tab(), "Video")
        tabs.addTab(self._build_audio_tab(), "Audio")
        tabs.addTab(self._build_output_tab(), "Output")
        tabs.addTab(self._build_hotkeys_tab(), "Hotkeys")
        tabs.addTab(self._build_advanced_tab(), "Advanced")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load_into_ui()

    # ── tabs ────────────────────────────────────────────────────

    def _build_capture_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.capture_mode = QComboBox()
        self.capture_mode.addItem("Single monitor", "monitor")
        self.capture_mode.addItem("Full desktop (all monitors)", "full_desktop")
        self.capture_mode.addItem("Custom region", "region")
        form.addRow("Capture area", self.capture_mode)

        self.monitor = QComboBox()
        for m in list_monitors():
            self.monitor.addItem(m.label, m.index)
        form.addRow("Monitor", self.monitor)

        region_row = QHBoxLayout()
        self.region_label = QLabel("—")
        self.region_btn = QPushButton("Select region…")
        self.region_btn.clicked.connect(self._pick_region)
        region_row.addWidget(self.region_label, 1)
        region_row.addWidget(self.region_btn)
        form.addRow("Region", region_row)

        self.fps = QComboBox()
        for f in (15, 24, 25, 30, 48, 50, 60):
            self.fps.addItem(f"{f} FPS", f)
        form.addRow("Frame rate", self.fps)

        self.show_cursor = QCheckBox("Show mouse cursor in recording")
        form.addRow("", self.show_cursor)

        self.countdown = QSpinBox()
        self.countdown.setRange(0, 15)
        self.countdown.setSuffix(" sec")
        form.addRow("Countdown", self.countdown)

        self.capture_mode.currentIndexChanged.connect(self._sync_capture_mode_ui)
        return w

    def _build_video_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.resolution = QComboBox()
        for key, label in (
            ("native", "Native (source resolution)"),
            ("720p", "720p (1280×720)"),
            ("1080p", "1080p HD (1920×1080)"),
            ("1440p", "1440p (2560×1440)"),
            ("4k", "4K (3840×2160)"),
            ("custom", "Custom…"),
        ):
            self.resolution.addItem(label, key)
        form.addRow("Output resolution", self.resolution)

        custom_row = QHBoxLayout()
        self.custom_w = QSpinBox()
        self.custom_w.setRange(320, 7680)
        self.custom_w.setSingleStep(2)
        self.custom_h = QSpinBox()
        self.custom_h.setRange(240, 4320)
        self.custom_h.setSingleStep(2)
        custom_row.addWidget(self.custom_w)
        custom_row.addWidget(QLabel("×"))
        custom_row.addWidget(self.custom_h)
        form.addRow("Custom size", custom_row)

        self.quality = QComboBox()
        for key, label in (
            ("low", "Low (smaller files)"),
            ("medium", "Medium"),
            ("high", "High (recommended)"),
            ("ultra", "Ultra (best quality)"),
        ):
            self.quality.addItem(label, key)
        form.addRow("Quality", self.quality)

        self.codec = QComboBox()
        self.codec.addItem(encoder_label("auto"), "auto")
        info = find_ffmpeg_info()
        names = (info.working_encoders if info and info.working_encoders else None) or [
            "libx264"
        ]
        for name in names:
            self.codec.addItem(encoder_label(name), name)
        form.addRow("Video encoder", self.codec)

        self.use_hw = QCheckBox("Prefer hardware encoder when Auto")
        form.addRow("", self.use_hw)

        self.bitrate_mode = QComboBox()
        self.bitrate_mode.addItem("Quality (CRF / CQ)", "crf")
        self.bitrate_mode.addItem("Target bitrate", "bitrate")
        form.addRow("Rate control", self.bitrate_mode)

        self.video_bitrate = QSpinBox()
        self.video_bitrate.setRange(1000, 100000)
        self.video_bitrate.setSuffix(" kbps")
        self.video_bitrate.setSingleStep(500)
        form.addRow("Video bitrate", self.video_bitrate)

        self.container = QComboBox()
        self.container.addItem("MP4 (compatible)", "mp4")
        self.container.addItem("MKV (robust)", "mkv")
        form.addRow("Container", self.container)

        self.resolution.currentIndexChanged.connect(self._sync_resolution_ui)
        return w

    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.audio_mode = QComboBox()
        for key, label in (
            ("both", "Microphone + System audio"),
            ("mic", "Microphone only"),
            ("system", "System audio only"),
            ("none", "No audio"),
        ):
            self.audio_mode.addItem(label, key)
        form.addRow("Audio mode", self.audio_mode)

        self.mic_device = QComboBox()
        self.system_device = QComboBox()
        self._populate_audio_placeholders()
        self._refresh_audio_btn = QPushButton("Refresh devices")
        self._refresh_audio_btn.clicked.connect(self._refresh_audio_devices)
        self._refresh_audio_devices_async()
        form.addRow("Microphone", self.mic_device)
        form.addRow("System audio (loopback)", self.system_device)
        mic_hint = QLabel(
            "Auto always prefers an external mic (USB / headset / Bluetooth) when connected; "
            "built-in laptop mic is used only if no external mic is found."
        )
        mic_hint.setWordWrap(True)
        mic_hint.setStyleSheet("color:#9aa0a6; font-size:11px;")
        form.addRow(mic_hint)

        self.mic_vol = QDoubleSpinBox()
        self.mic_vol.setRange(0.0, 2.0)
        self.mic_vol.setSingleStep(0.05)
        self.mic_vol.setDecimals(2)
        form.addRow("Mic gain", self.mic_vol)

        self.sys_vol = QDoubleSpinBox()
        self.sys_vol.setRange(0.0, 2.0)
        self.sys_vol.setSingleStep(0.05)
        self.sys_vol.setDecimals(2)
        form.addRow("System gain", self.sys_vol)

        self.audio_bitrate = QComboBox()
        for b in (128, 160, 192, 256, 320):
            self.audio_bitrate.addItem(f"{b} kbps AAC", b)
        form.addRow("Audio bitrate", self.audio_bitrate)

        self.sample_rate = QComboBox()
        for r in (44100, 48000):
            self.sample_rate.addItem(f"{r} Hz", r)
        form.addRow("Sample rate", self.sample_rate)

        self.mic_noise_reduction = QCheckBox("Enable AI Noise Reduction (removes background hum/hiss)")
        form.addRow("", self.mic_noise_reduction)

        form.addRow("", self._refresh_audio_btn)

        hint = QLabel(
            "System audio uses WASAPI loopback (what you hear). "
            "No Stereo Mix driver required. Grant mic permission if Windows asks."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#9aa0a6; font-size:11px;")
        form.addRow(hint)
        return w

    def _build_output_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        path_row = QHBoxLayout()
        self.output_dir = QLineEdit()
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_output)
        path_row.addWidget(self.output_dir, 1)
        path_row.addWidget(browse)
        form.addRow("Save folder", path_row)

        self.filename_pattern = QLineEdit()
        self.filename_pattern.setPlaceholderText("Screenme_%Y-%m-%d_%H-%M-%S")
        form.addRow("Filename pattern", self.filename_pattern)

        hint = QLabel("Uses Python strftime codes, e.g. %Y %m %d %H %M %S")
        hint.setStyleSheet("color:#9aa0a6; font-size:11px;")
        form.addRow("", hint)
        return w

    def _build_hotkeys_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.hk_start = QLineEdit()
        self.hk_pause = QLineEdit()
        self.hk_cancel = QLineEdit()
        form.addRow("Start / Stop", self.hk_start)
        form.addRow("Pause / Resume", self.hk_pause)
        form.addRow("Cancel / Abort", self.hk_cancel)
        hint = QLabel(
            "Format: &lt;ctrl&gt;+&lt;shift&gt;+r  (pynput style). "
            "Applied immediately on Save."
        )
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.RichText)
        hint.setStyleSheet("color:#9aa0a6; font-size:11px;")
        form.addRow(hint)
        return w

    def _build_advanced_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)

        self.exclude_overlay = QCheckBox("Exclude control overlay from recording")
        form.addRow("", self.exclude_overlay)

        self.always_on_top = QCheckBox("Keep control bar always on top")
        form.addRow("", self.always_on_top)

        self.minimize_tray = QCheckBox("Allow minimize to tray")
        form.addRow("", self.minimize_tray)

        self.rtbuf = QLineEdit()
        form.addRow("FFmpeg rtbufsize", self.rtbuf)

        self.tqs = QSpinBox()
        self.tqs.setRange(64, 4096)
        form.addRow("Thread queue size", self.tqs)

        info = find_ffmpeg_info()
        if info:
            ff_label = QLabel(f"FFmpeg: {info.path}\nVersion: {info.version}")
        else:
            err = last_ffmpeg_probe_error()
            if err:
                ff_label = QLabel(f"FFmpeg found at: {err[0]}\nFailed to run: {err[1]}")
            else:
                ff_label = QLabel("FFmpeg: NOT FOUND — put ffmpeg.exe in Screenme\\bin")
            ff_label.setStyleSheet("color:#ff5252;")
        ff_label.setWordWrap(True)
        form.addRow(ff_label)

        # CPU vendor + recommended encoder (informational)
        try:
            from app.core.cpu_detect import get_cpu_vendor, preferred_hw_encoder_order
            from app.core.ffmpeg_finder import encoder_label as _enc_label
            cpu_vendor = get_cpu_vendor()
            enc_order = preferred_hw_encoder_order()
            primary_enc = enc_order[0] if enc_order else "libx264"
            cpu_text = (
                f"CPU: {cpu_vendor.upper() if cpu_vendor != 'unknown' else 'Unknown'}"
                f"  →  Preferred encoder: {_enc_label(primary_enc)}"
            )
        except Exception:
            cpu_text = "CPU: detection unavailable"
        cpu_info_lbl = QLabel(cpu_text)
        cpu_info_lbl.setStyleSheet("color:#81c784; font-size:11px; font-weight:600;")
        cpu_info_lbl.setWordWrap(True)
        form.addRow(cpu_info_lbl)

        # Re-probe encoders (useful after GPU driver update)
        self._reprobe_status_lbl = QLabel("")
        self._reprobe_status_lbl.setStyleSheet("color:#9aa0a6; font-size:11px;")
        reprobe_btn = QPushButton("Re-probe encoders…")
        reprobe_btn.setToolTip(
            "Clear the encoder cache and re-detect which GPU encoders work on this machine.\n"
            "This may take up to 20 seconds."
        )
        reprobe_btn.clicked.connect(self._reprobe_encoders)
        reprobe_row = QHBoxLayout()
        reprobe_row.addWidget(reprobe_btn)
        reprobe_row.addWidget(self._reprobe_status_lbl, 1)
        form.addRow("", reprobe_row)

        # Reset to factory defaults
        reset_btn = QPushButton("Reset to defaults")
        reset_btn.setToolTip("Restore all settings to their factory defaults.")
        reset_btn.clicked.connect(self._on_reset_defaults)
        form.addRow("", reset_btn)

        return w

    # ── helpers ─────────────────────────────────────────────────

    def _sync_capture_mode_ui(self) -> None:
        mode = self.capture_mode.currentData()
        self.monitor.setEnabled(mode == "monitor")
        self.region_btn.setEnabled(mode == "region")

    def _sync_resolution_ui(self) -> None:
        custom = self.resolution.currentData() == "custom"
        self.custom_w.setEnabled(custom)
        self.custom_h.setEnabled(custom)

    def _reprobe_encoders(self) -> None:
        """Clear the encoder cache and re-run the working-encoder probe."""
        from app.core.ffmpeg_finder import clear_encoder_cache, find_ffmpeg_info, encoder_label
        self._reprobe_status_lbl.setText("Probing… (may take ~20 s)")
        QApplication.processEvents()  # paint the label before blocking
        clear_encoder_cache()
        info = find_ffmpeg_info(probe_encoders=True)  # explicit synchronous re-probe
        if info:
            names = info.working_encoders or ["libx264"]
            # Refresh the codec dropdown in Video tab
            self.codec.clear()
            self.codec.addItem(encoder_label("auto"), "auto")
            for name in names:
                self.codec.addItem(encoder_label(name), name)
            self._select_data(self.codec, self.settings.video_codec)
            self._reprobe_status_lbl.setText(f"Done: {', '.join(names)}")
        else:
            err = last_ffmpeg_probe_error()
            if err:
                self._reprobe_status_lbl.setText(f"Failed ({err[0].name}): {err[1][:60]}")
            else:
                self._reprobe_status_lbl.setText("FFmpeg not found")

    def _on_reset_defaults(self) -> None:
        """Restore all settings to factory defaults."""
        from PySide6.QtWidgets import QMessageBox
        ans = QMessageBox.question(
            self,
            "Reset to Defaults",
            "Reset all settings to factory defaults?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            from app.core.settings import Settings as _Settings
            self.settings = _Settings()
            self._load_into_ui()

    def _pick_region(self) -> None:
        self.hide()
        self._region_selector = RegionSelector()
        self._region_selector.region_selected.connect(self._on_region)
        self._region_selector.cancelled.connect(self._on_region_cancel)
        # Use show() instead of showFullScreen() so multi-monitor virtual desktop geometry is preserved
        self._region_selector.show()
        self._region_selector.raise_()
        self._region_selector.activateWindow()

    def _on_region(self, x: int, y: int, w: int, h: int) -> None:
        self.settings.region_x = x
        self.settings.region_y = y
        self.settings.region_w = w
        self.settings.region_h = h
        self.region_label.setText(f"{x},{y}  {w}×{h}")
        self.show()
        self.raise_()

    def _on_region_cancel(self) -> None:
        self.show()
        self.raise_()

    def _browse_output(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Output folder", self.output_dir.text() or str(Path.home())
        )
        if path:
            self.output_dir.setText(path)

    def _populate_audio_placeholders(self) -> None:
        self.mic_device.clear()
        self.system_device.clear()
        self.mic_device.addItem("Auto (prefer external mic)", "")
        if self.settings.mic_device:
            self.mic_device.addItem(self.settings.mic_device, self.settings.mic_device)
        self.system_device.addItem("Default system loopback", "auto")
        if self.settings.system_device and self.settings.system_device != "auto":
            self.system_device.addItem(self.settings.system_device, self.settings.system_device)

    def _refresh_audio_devices_async(self) -> None:
        if self._audio_scanning:
            return
        self._audio_scanning = True
        self._refresh_audio_btn.setEnabled(False)
        self._refresh_audio_btn.setText("Refreshing…")

        def _worker() -> None:
            mics: list[tuple[str, str]] = []
            loops: list[str] = []
            try:
                from app.capture.audio_recorder import com_thread_scope, is_external_mic

                with com_thread_scope():
                    import soundcard as sc

                    for m in sc.all_microphones(include_loopback=False):
                        tag = " [external]" if is_external_mic(m.name) else " [built-in]"
                        mics.append((f"{m.name}{tag}", m.name))
                    for m in sc.all_microphones(include_loopback=True):
                        if getattr(m, "isloopback", False):
                            loops.append(m.name)
            except Exception:
                pass
            try:
                self.audio_devices_ready.emit(mics, loops)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True, name="screenme-audio-scan").start()

    @Slot(list, list)
    def _on_audio_devices_ready(self, mics: list, loops: list) -> None:
        self._audio_scanning = False
        self._refresh_audio_btn.setEnabled(True)
        self._refresh_audio_btn.setText("Refresh devices")

        cur_mic = self.mic_device.currentData()
        if cur_mic is None:
            cur_mic = self.settings.mic_device
        cur_sys = self.system_device.currentData() or self.settings.system_device or "auto"

        self.mic_device.clear()
        self.mic_device.addItem("Auto (prefer external mic)", "")
        seen_mics = {""}
        for label, name in mics:
            self.mic_device.addItem(label, name)
            seen_mics.add(name)
        if cur_mic and cur_mic not in seen_mics:
            self.mic_device.addItem(f"{cur_mic} (disconnected)", cur_mic)

        self.system_device.clear()
        self.system_device.addItem("Default system loopback", "auto")
        seen_loops = {"auto"}
        for name in loops:
            self.system_device.addItem(name, name)
            seen_loops.add(name)
        if cur_sys and cur_sys not in seen_loops:
            self.system_device.addItem(f"{cur_sys} (disconnected)", cur_sys)

        self._select_data(self.mic_device, cur_mic or "")
        self._select_data(self.system_device, cur_sys or "auto")

    def _refresh_audio_devices(self) -> None:
        self._refresh_audio_devices_async()

    def _select_data(self, combo: QComboBox, data) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == data:
                combo.setCurrentIndex(i)
                return

    def _load_into_ui(self) -> None:
        s = self.settings
        self._select_data(self.capture_mode, s.capture_mode)
        self._select_data(self.monitor, s.monitor_index)
        self.region_label.setText(
            f"{s.region_x},{s.region_y}  {s.region_w}×{s.region_h}"
        )
        self._select_data(self.fps, s.framerate)
        self.show_cursor.setChecked(s.show_cursor)
        self.countdown.setValue(s.countdown_seconds)

        self._select_data(self.resolution, s.resolution_mode)
        self.custom_w.setValue(s.custom_width)
        self.custom_h.setValue(s.custom_height)
        self._select_data(self.quality, s.quality)
        self._select_data(self.codec, s.video_codec)
        self.use_hw.setChecked(s.use_hardware_encode)
        self._select_data(self.bitrate_mode, s.bitrate_mode)
        self.video_bitrate.setValue(s.video_bitrate_kbps)
        self._select_data(self.container, s.container)

        self._select_data(self.audio_mode, s.audio_mode)
        self._select_data(self.mic_device, s.mic_device)
        self._select_data(self.system_device, s.system_device or "auto")
        self.mic_vol.setValue(s.mic_volume)
        self.sys_vol.setValue(s.system_volume)
        self._select_data(self.audio_bitrate, s.audio_bitrate_kbps)
        self._select_data(self.sample_rate, s.sample_rate)
        self.mic_noise_reduction.setChecked(s.mic_noise_reduction)

        self.output_dir.setText(s.output_dir)
        self.filename_pattern.setText(s.filename_pattern)

        self.hk_start.setText(s.hotkey_start_stop)
        self.hk_pause.setText(s.hotkey_pause)
        self.hk_cancel.setText(s.hotkey_cancel)

        self.exclude_overlay.setChecked(s.exclude_overlay_from_capture)
        self.always_on_top.setChecked(s.always_on_top)
        self.minimize_tray.setChecked(s.minimize_to_tray)
        self.rtbuf.setText(s.rtbufsize)
        self.tqs.setValue(s.thread_queue_size)

        self._sync_capture_mode_ui()
        self._sync_resolution_ui()

    def _on_save(self) -> None:
        s = self.settings

        hotkeys = {
            "Start / Stop": self.hk_start.text().strip() or s.hotkey_start_stop,
            "Pause / Resume": self.hk_pause.text().strip() or s.hotkey_pause,
            "Cancel / Abort": self.hk_cancel.text().strip() or s.hotkey_cancel,
        }
        for label, combo in hotkeys.items():
            if not validate_hotkey(combo):
                QMessageBox.warning(
                    self,
                    "Invalid hotkey",
                    f"'{combo}' is not a valid hotkey for {label}.\n"
                    "Use the format <ctrl>+<shift>+r",
                )
                return
        if len({c.lower() for c in hotkeys.values()}) != len(hotkeys):
            QMessageBox.warning(self, "Duplicate hotkeys", "Each action needs a different hotkey.")
            return

        out_dir = self.output_dir.text().strip() or s.output_dir
        try:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            if not os.access(out_dir, os.W_OK):
                raise PermissionError("folder is not writable")
        except Exception as exc:
            QMessageBox.warning(
                self, "Save folder unusable", f"Cannot use '{out_dir}':\n{exc}"
            )
            return

        s.capture_mode = self.capture_mode.currentData()
        s.monitor_index = int(self.monitor.currentData() or 0)
        s.framerate = int(self.fps.currentData() or 30)
        s.show_cursor = self.show_cursor.isChecked()
        s.draw_mouse = s.show_cursor
        s.countdown_seconds = self.countdown.value()

        s.resolution_mode = self.resolution.currentData()
        s.custom_width = self.custom_w.value()
        s.custom_height = self.custom_h.value()
        s.quality = self.quality.currentData()
        s.video_codec = self.codec.currentData()
        s.use_hardware_encode = self.use_hw.isChecked()
        s.bitrate_mode = self.bitrate_mode.currentData()
        s.video_bitrate_kbps = self.video_bitrate.value()
        s.container = self.container.currentData()

        s.audio_mode = self.audio_mode.currentData()
        s.mic_device = self.mic_device.currentData() or ""
        sys_d = self.system_device.currentData()
        s.system_device = "" if sys_d in (None, "auto") else str(sys_d)
        s.mic_volume = self.mic_vol.value()
        s.system_volume = self.sys_vol.value()
        s.audio_bitrate_kbps = int(self.audio_bitrate.currentData() or 192)
        s.sample_rate = int(self.sample_rate.currentData() or 48000)
        s.mic_noise_reduction = self.mic_noise_reduction.isChecked()

        s.output_dir = out_dir
        s.filename_pattern = self.filename_pattern.text().strip() or s.filename_pattern

        s.hotkey_start_stop = hotkeys["Start / Stop"]
        s.hotkey_pause = hotkeys["Pause / Resume"]
        s.hotkey_cancel = hotkeys["Cancel / Abort"]

        s.exclude_overlay_from_capture = self.exclude_overlay.isChecked()
        s.always_on_top = self.always_on_top.isChecked()
        s.minimize_to_tray = self.minimize_tray.isChecked()
        s.rtbufsize = self.rtbuf.text().strip() or "256M"
        s.thread_queue_size = self.tqs.value()

        s.save()
        self.accept()
