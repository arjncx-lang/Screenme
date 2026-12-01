"""FFmpeg video + soundcard dual-audio recorder engine."""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Callable

from app.capture.devices import resolve_capture_geometry
from app.core.ffmpeg_finder import FFmpegInfo, find_ffmpeg_info, pick_video_encoder
from app.core.paths import clean_stale_temp_files, temp_dir
from app.core.settings import QUALITY_PRESETS, RESOLUTION_PRESETS, Settings

log = logging.getLogger("screenme.recorder")


class RecorderState(Enum):
    IDLE = auto()
    COUNTDOWN = auto()
    RECORDING = auto()
    PAUSED = auto()
    STOPPING = auto()
    ERROR = auto()


@dataclass
class RecorderStatus:
    state: RecorderState = RecorderState.IDLE
    elapsed_sec: float = 0.0
    output_path: str = ""
    message: str = ""
    fps: float = 0.0
    drop_hint: str = ""
    encoder: str = ""
    error: str = ""


ProgressCallback = Callable[[RecorderStatus], None]


@dataclass
class _Segment:
    video_path: Path
    audio_path: Path | None
    started_at: float


class ScreenRecorder:
    """
    Stable recording engine:
    - Video: FFmpeg gdigrab + verified encoder (NVENC/QSV/AMF/x264)
    - Audio: soundcard mic + WASAPI loopback mixed to WAV (reliable dual audio)
    - Pause = new segment; stop concatenates / muxes to final file
    - Overlay exclusion is handled in the UI layer
    """

    def __init__(self, settings: Settings, on_status: ProgressCallback | None = None):
        self.settings = settings
        self.on_status = on_status or (lambda s: None)
        self._state = RecorderState.IDLE
        self._proc: subprocess.Popen | None = None
        self._audio: DualAudioRecorder | None = None
        self._stderr_thread: threading.Thread | None = None
        self._timer_thread: threading.Thread | None = None
        self._stop_timer = threading.Event()
        self._lock = threading.RLock()
        self._segments: list[_Segment] = []
        self._session_started: float = 0.0
        self._elapsed_offset: float = 0.0
        self._segment_started: float = 0.0
        self._final_path: Path | None = None
        self._session_dir: Path | None = None
        self._session_start_dt: datetime | None = None
        self._session_end_dt: datetime | None = None
        self._stderr_q: deque[str] = deque(maxlen=200)  # bounded: long sessions can't leak
        self._ready = threading.Event()  # set once FFmpeg has opened input + encoder
        self._video_t0 = 0.0  # monotonic time FFmpeg opened the capture (video t=0)
        self._last_fps = 0.0
        self._encoder_used = ""
        self._countdown_cancel = threading.Event()

    @property
    def state(self) -> RecorderState:
        return self._state

    @property
    def session_dir(self) -> Path | None:
        """Active (or last) session folder for screenshots / saved files."""
        return self._session_dir

    def is_active(self) -> bool:
        return self._state in (
            RecorderState.COUNTDOWN,
            RecorderState.RECORDING,
            RecorderState.PAUSED,
            RecorderState.STOPPING,
        )

    def start(self) -> None:
        with self._lock:
            if self._state not in (RecorderState.IDLE, RecorderState.ERROR):
                raise RuntimeError(f"Cannot start from state {self._state.name}")
            self._segments.clear()
            self._elapsed_offset = 0.0
            self._session_started = 0.0
            self._segment_started = 0.0
            self._last_fps = 0.0
            self._session_start_dt = datetime.now()
            self._session_end_dt = None
            self._session_dir = self._create_pending_session_dir(self._session_start_dt)
            # Provisional video path inside session; renamed/finalized on stop
            ext = ".mkv" if self.settings.container == "mkv" else ".mp4"
            self._final_path = self._session_dir / f"recording{ext}"
            self._countdown_cancel.clear()

            countdown = max(0, int(self.settings.countdown_seconds))
            if countdown > 0:
                self._set_state(RecorderState.COUNTDOWN, message=f"Starting in {countdown}…")
                threading.Thread(
                    target=self._countdown_then_record,
                    args=(countdown,),
                    daemon=True,
                    name="screenme-countdown",
                ).start()
                return
            try:
                self._begin_segment()
            except Exception:
                self._abandon_failed_start()
                raise

    def _abandon_failed_start(self) -> None:
        """Undo a start that never reached RECORDING (no leaked procs/folders)."""
        self._kill_ffmpeg()
        if self._audio is not None:
            try:
                self._audio.stop(timeout=2)
            except Exception:
                pass
            self._audio = None
        self._stop_timer_loop()
        self._cleanup_segments()
        self._discard_pending_session()
        self._elapsed_offset = 0.0
        self._segment_started = 0.0
        self._state = RecorderState.IDLE

    def cancel_countdown(self) -> None:
        self._countdown_cancel.set()
        with self._lock:
            if self._state == RecorderState.COUNTDOWN:
                self._discard_pending_session()
                self._elapsed_offset = 0.0
                self._segment_started = 0.0
                self._set_state(RecorderState.IDLE, message="Countdown cancelled")

    def pause(self) -> None:
        with self._lock:
            if self._state != RecorderState.RECORDING:
                return
            self._set_state(RecorderState.STOPPING, message="Pausing…")
            self._stop_capture_graceful()
            self._elapsed_offset += max(0.0, time.monotonic() - self._segment_started)
            self._stop_timer_loop()
            self._set_state(RecorderState.PAUSED, message="Paused")

    def resume(self) -> None:
        with self._lock:
            if self._state != RecorderState.PAUSED:
                return
            self._begin_segment()

    def stop(self, custom_name: str = "") -> Path | None:
        with self._lock:
            if self._state == RecorderState.COUNTDOWN:
                self.cancel_countdown()
                return None
            if self._state not in (
                RecorderState.RECORDING,
                RecorderState.PAUSED,
            ):
                return None

            self._session_end_dt = datetime.now()
            # Reset timer immediately so UI shows 00:00 while finalizing
            self._stop_timer_loop()
            self._elapsed_offset = 0.0
            self._segment_started = 0.0
            self._last_fps = 0.0
            self._set_state(
                RecorderState.STOPPING,
                message="Finalizing…",
            )

            if self._proc is not None or self._audio is not None:
                self._stop_capture_graceful()

            final = self._finalize_output(custom_name=custom_name)
            # Keep timer at zero for idle/ready state
            self._elapsed_offset = 0.0
            self._segment_started = 0.0
            if final:
                folder = final.parent.name
                self._set_state(
                    RecorderState.IDLE,
                    message=f"Saved · {folder}",
                    output_path=str(final),
                )
            else:
                self._set_state(
                    RecorderState.ERROR, error="No valid recording produced"
                )
            return final

    def force_abort(self) -> None:
        with self._lock:
            if (
                self._state == RecorderState.IDLE
                and self._proc is None
                and self._audio is None
            ):
                return  # nothing to abort (e.g. a finished stop just completed)
            self._countdown_cancel.set()
            self._kill_ffmpeg()
            if self._audio:
                try:
                    self._audio.stop(timeout=2)
                except Exception:
                    pass
                self._audio = None
            self._stop_timer_loop()
            self._cleanup_segments()
            self._discard_pending_session()
            self._elapsed_offset = 0.0
            self._segment_started = 0.0
            self._last_fps = 0.0
            self._set_state(RecorderState.IDLE, message="Aborted")

    # ── internals ───────────────────────────────────────────────

    def _countdown_then_record(self, seconds: int) -> None:
        for i in range(seconds, 0, -1):
            with self._lock:
                if self._countdown_cancel.is_set() or self._state != RecorderState.COUNTDOWN:
                    return
                self._set_state(RecorderState.COUNTDOWN, message=f"Starting in {i}…")
            if self._countdown_cancel.wait(1):
                return
        with self._lock:
            if self._countdown_cancel.is_set() or self._state != RecorderState.COUNTDOWN:
                return
            try:
                self._begin_segment()
            except Exception as exc:
                log.exception("Failed to start recording")
                self._abandon_failed_start()
                self._set_state(RecorderState.ERROR, error=str(exc))

    def _begin_segment(self) -> None:
        info = find_ffmpeg_info()
        if not info or not info.ok:
            raise RuntimeError(
                "FFmpeg not found. Place ffmpeg.exe in the Screenme\\bin folder."
            )
        if not info.has_gdigrab:
            raise RuntimeError(
                "This FFmpeg build lacks gdigrab (Windows screen capture)."
            )

        # Disk-space guard: fail early with a clear message rather than letting
        # FFmpeg silently die mid-recording when the drive fills up.
        try:
            import shutil as _shutil
            free_bytes = _shutil.disk_usage(self.settings.output_dir).free
            if free_bytes < 512 * 1024 * 1024:  # 512 MB threshold
                raise RuntimeError(
                    f"Low disk space: only {free_bytes // (1024 * 1024)} MB free "
                    f"in {self.settings.output_dir}. "
                    "Free at least 512 MB and try again."
                )
        except OSError:
            pass  # Network drive or permission issue — proceed optimistically

        stamp = f"{int(time.time() * 1000)}_{len(self._segments)}"
        video_out = temp_dir() / f"seg_{stamp}.mkv"
        audio_out = temp_dir() / f"seg_{stamp}.wav"

        creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]

        # Launch FFmpeg first and wait until it has opened the capture + encoder;
        # audio starts only then so both streams share (nearly) the same t=0.
        # If a hardware encoder refuses to start, retry once with software x264.
        encoder_override = ""
        proc: subprocess.Popen | None = None
        for attempt in (0, 1):
            cmd = self._build_video_cmd(info, video_out, encoder_override)
            log.info("FFmpeg cmd: %s", " ".join(shlex.quote(c) for c in cmd))
            self._ready.clear()
            self._stderr_q.clear()
            self._video_t0 = 0.0
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=creation,
                )
            except Exception as exc:
                raise RuntimeError(f"Failed to launch FFmpeg: {exc}") from exc
            self._proc = proc
            self._stderr_thread = threading.Thread(
                target=self._read_stderr,
                args=(proc,),
                daemon=True,
                name="screenme-ffmpeg-stderr",
            )
            self._stderr_thread.start()

            tail = self._wait_ffmpeg_ready(proc)
            if tail is None:
                break
            self._proc = None
            log.error("FFmpeg failed to start (encoder=%s)\n%s", self._encoder_used, tail)
            if attempt == 0 and self._encoder_used != "libx264":
                log.warning("Retrying with software encoder libx264")
                encoder_override = "libx264"
                continue
            raise RuntimeError(
                self._friendly_ffmpeg_error(tail) or "FFmpeg failed to start. See log."
            )

        audio_path: Path | None = None
        if (self.settings.audio_mode or "none").lower() != "none":
            from app.capture.audio_recorder import DualAudioRecorder

            self._audio = DualAudioRecorder(
                mode=self.settings.audio_mode,
                sample_rate=self.settings.sample_rate,
                mic_volume=self.settings.mic_volume,
                system_volume=self.settings.system_volume,
                mic_name=self.settings.mic_device,
                system_name=self.settings.system_device,
            )
            self._audio.start(audio_out, t0=self._video_t0 or None)
            audio_path = audio_out

        self._segments.append(
            _Segment(video_path=video_out, audio_path=audio_path, started_at=time.monotonic())
        )
        self._segment_started = time.monotonic()
        if not self._session_started:
            self._session_started = self._segment_started

        self._start_timer_loop()
        self._set_state(
            RecorderState.RECORDING,
            message="Recording",
            output_path=str(self._final_path or ""),
            encoder=self._encoder_used,
        )
        threading.Thread(
            target=self._watch_process, args=(proc,), daemon=True, name="screenme-watch"
        ).start()

    def _wait_ffmpeg_ready(self, proc: subprocess.Popen, timeout: float = 20.0) -> str | None:
        """Return None when FFmpeg is capturing, or its stderr tail if it died."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._ready.is_set():
                return None
            if proc.poll() is not None:
                if self._stderr_thread is not None:
                    self._stderr_thread.join(timeout=1)
                return "\n".join(list(self._stderr_q)[-40:]) or f"exit code {proc.returncode}"
            time.sleep(0.02)
        return None  # slow start but alive: carry on

    def _watch_process(self, proc: subprocess.Popen) -> None:
        code = proc.wait()
        with self._lock:
            # Ignore processes we stopped ourselves (pause/stop/abort) or stale ones
            if (
                proc is not self._proc
                or self._state != RecorderState.RECORDING
                or code in (0, None)
            ):
                return
            tail = "\n".join(list(self._stderr_q)[-40:])
            log.error("FFmpeg exited early code=%s\n%s", code, tail)
            self._proc = None
            self._stop_timer_loop()
            if self._audio:
                try:
                    self._audio.stop(timeout=2)
                except Exception:
                    pass
                self._audio = None

            hint = self._friendly_ffmpeg_error(tail)
            reason = hint or f"FFmpeg exited unexpectedly (code {code}). See log."

            # Try to keep whatever was captured instead of throwing it away
            salvaged: Path | None = None
            self._session_end_dt = datetime.now()
            try:
                salvaged = self._finalize_output(custom_name="recording_recovered")
            except Exception:
                log.exception("Salvage after FFmpeg crash failed")
            self._elapsed_offset = 0.0
            self._segment_started = 0.0
            if salvaged:
                self._set_state(
                    RecorderState.ERROR,
                    error=f"{reason}\n\nThe part recorded so far was saved:\n{salvaged}",
                    output_path=str(salvaged),
                )
            else:
                self._cleanup_segments()
                self._discard_pending_session()
                self._set_state(RecorderState.ERROR, error=reason)

    @staticmethod
    def _friendly_ffmpeg_error(tail: str) -> str:
        low = tail.lower()
        if "nvenc" in low and ("driver" in low or "not support" in low):
            return (
                "NVIDIA encoder failed (driver too old for this FFmpeg). "
                "Screenme will prefer a working encoder — try again, or set encoder to x264."
            )
        if "error while opening encoder" in low:
            return "Video encoder failed to open. Try Settings → Video → encoder = x264 CPU."
        if "could not find" in low and "audio" in low:
            return "Audio device not found. Check Settings → Audio devices."
        return ""

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        if not proc.stderr:
            return
        fps_re = re.compile(r"fps=\s*([\d.]+)")
        pending = b""
        try:
            # FFmpeg ends progress lines with \r, so split on both \r and \n
            while True:
                chunk = proc.stderr.read1(4096)  # type: ignore[attr-defined]
                if not chunk:
                    break
                pending += chunk
                parts = re.split(rb"[\r\n]+", pending)
                pending = parts.pop()
                if len(pending) > 65536:
                    pending = b""
                for raw in parts:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    if line.startswith("Input #0"):
                        self._video_t0 = time.monotonic()
                    if line.startswith("Output #0"):
                        self._ready.set()
                    m = fps_re.search(line)
                    if m:
                        try:
                            self._last_fps = float(m.group(1))
                        except ValueError:
                            pass
                        continue  # progress spam stays out of the error tail
                    self._stderr_q.append(line)
                    low = line.lower()
                    if "error" in low or "failed" in low:
                        log.warning("ffmpeg: %s", line)
        except Exception:
            pass

    def _start_timer_loop(self) -> None:
        self._stop_timer.set()  # retire any previous loop (e.g. after resume)
        stop = threading.Event()
        self._stop_timer = stop

        def _loop():
            import shutil as _shutil

            tick = 0
            while not stop.is_set():
                if self._state == RecorderState.RECORDING:
                    elapsed = self._elapsed_offset + (
                        time.monotonic() - self._segment_started
                    )
                    self._emit(
                        RecorderStatus(
                            state=self._state,
                            elapsed_sec=elapsed,
                            output_path=str(self._final_path or ""),
                            message="Recording",
                            fps=self._last_fps,
                            encoder=self._encoder_used,
                        )
                    )
                    tick += 1
                    # Check free disk space every ~5s so an unattended recording
                    # auto-saves cleanly before hitting 0 bytes.
                    if tick % 20 == 0:
                        try:
                            free_bytes = _shutil.disk_usage(self.settings.output_dir).free
                            if free_bytes < 256 * 1024 * 1024:
                                log.warning(
                                    "Low disk space (%d MB free); auto-stopping recording",
                                    free_bytes // (1024 * 1024),
                                )
                                stop.set()
                                threading.Thread(
                                    target=self.stop,
                                    daemon=True,
                                    name="screenme-disk-stop",
                                ).start()
                                break
                        except OSError:
                            pass
                stop.wait(0.25)

        self._timer_thread = threading.Thread(
            target=_loop, daemon=True, name="screenme-timer"
        )
        self._timer_thread.start()

    def _stop_timer_loop(self) -> None:
        self._stop_timer.set()

    def _stop_capture_graceful(self) -> None:
        # Tell FFmpeg to begin draining immediately so audio/video end together,
        # then stop audio while FFmpeg finishes flushing.
        proc = self._proc
        if proc and proc.poll() is None and proc.stdin:
            try:
                proc.stdin.write(b"q")
                proc.stdin.flush()
            except Exception:
                pass
        if self._audio is not None:
            try:
                self._audio.stop(timeout=6)
                if self._audio.error:
                    log.warning("Audio error: %s", self._audio.error)
            except Exception:
                log.exception("audio stop")
            self._audio = None
        self._stop_ffmpeg_graceful()

    def _stop_ffmpeg_graceful(self) -> None:
        proc = self._proc
        if not proc:
            return
        try:
            if proc.poll() is None and proc.stdin:
                try:
                    proc.stdin.write(b"q")
                    proc.stdin.flush()
                except Exception:
                    pass
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                log.warning("FFmpeg did not exit on 'q'; killing")
                self._kill_ffmpeg()
        finally:
            self._proc = None

    def _kill_ffmpeg(self) -> None:
        proc = self._proc
        if not proc:
            return
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        self._proc = None

    def _create_pending_session_dir(self, start: datetime) -> Path:
        """
        Create a session folder under output_dir.
        Pending name uses start only; renamed on stop to include end time.
        Example final: 2026-07-26_14-30-05_to_14-35-22
        """
        root = Path(self.settings.output_dir)
        root.mkdir(parents=True, exist_ok=True)
        pending = root / f"{start.strftime('%Y-%m-%d_%H-%M-%S')}_recording"
        # Avoid clash if user starts twice in the same second
        n = 1
        candidate = pending
        while candidate.exists():
            candidate = root / f"{start.strftime('%Y-%m-%d_%H-%M-%S')}_recording_{n}"
            n += 1
        candidate.mkdir(parents=True, exist_ok=True)
        log.info("Session folder (pending): %s", candidate)
        return candidate

    def _finalize_session_dir_name(self) -> Path | None:
        """Rename pending session folder to include start + end times."""
        if not self._session_dir or not self._session_start_dt:
            return self._session_dir
        end = self._session_end_dt or datetime.now()
        start = self._session_start_dt
        # Same-day: 2026-07-26_14-30-05_to_14-35-22
        # Cross-midnight: include end date too
        if start.date() == end.date():
            name = (
                f"{start.strftime('%Y-%m-%d')}_"
                f"{start.strftime('%H-%M-%S')}_to_{end.strftime('%H-%M-%S')}"
            )
        else:
            name = (
                f"{start.strftime('%Y-%m-%d_%H-%M-%S')}_to_"
                f"{end.strftime('%Y-%m-%d_%H-%M-%S')}"
            )
        target = self._session_dir.parent / name
        n = 1
        while target.exists() and target.resolve() != self._session_dir.resolve():
            target = self._session_dir.parent / f"{name}_{n}"
            n += 1
        if target.resolve() != self._session_dir.resolve():
            try:
                self._session_dir.rename(target)
                self._session_dir = target
                log.info("Session folder finalized: %s", target)
            except Exception as exc:
                log.warning("Could not rename session folder: %s", exc)
        return self._session_dir

    def _discard_pending_session(self) -> None:
        """Remove empty pending session folder; keep folder if it has files."""
        d = self._session_dir
        start = self._session_start_dt
        self._session_dir = None
        self._session_start_dt = None
        self._session_end_dt = None
        self._final_path = None
        if not d or not d.is_dir():
            return
        try:
            leftover = list(d.iterdir())
            if not leftover:
                d.rmdir()
                return
            # Rename cancelled session so it's clear it was not completed
            if start is not None:
                end = datetime.now()
                name = (
                    f"{start.strftime('%Y-%m-%d')}_"
                    f"{start.strftime('%H-%M-%S')}_to_{end.strftime('%H-%M-%S')}_cancelled"
                )
                target = d.parent / name
                n = 1
                while target.exists():
                    target = d.parent / f"{name}_{n}"
                    n += 1
                try:
                    d.rename(target)
                except Exception:
                    pass
        except Exception:
            pass

    def _finalize_output(self, custom_name: str = "") -> Path | None:
        info = find_ffmpeg_info()
        if not info:
            return None

        # Rename folder to include end time before writing final file
        session = self._finalize_session_dir_name()
        if session is None:
            session = Path(self.settings.output_dir)
            session.mkdir(parents=True, exist_ok=True)

        ext = ".mkv" if self.settings.container == "mkv" else ".mp4"
        # Use user-provided name if given, otherwise fall back to "recording"
        stem = self._safe_stem(custom_name) if custom_name else "recording"
        final = session / f"{stem}{ext}"
        # Avoid overwriting a file with the same name in the same session folder
        if final.exists():
            n = 1
            while final.exists():
                final = session / f"{stem}_{n}{ext}"
                n += 1
        self._final_path = final

        muxed_parts: list[Path] = []
        try:
            valid_segs: list[_Segment] = []
            for seg in self._segments:
                if not seg.video_path.is_file() or seg.video_path.stat().st_size < 1024:
                    log.warning("Skipping empty video segment %s", seg.video_path)
                    continue
                valid_segs.append(seg)

            # Ensure all concatenated segments share the same stream count
            any_audio = any(self._seg_has_audio(s) for s in valid_segs)
            for i, seg in enumerate(valid_segs):
                part = temp_dir() / f"mux_{int(time.time() * 1000)}_{i}{final.suffix}"
                self._mux_segment(info, seg, part, force_silent_audio=any_audio)
                if part.is_file() and part.stat().st_size > 0:
                    muxed_parts.append(part)

            if not muxed_parts:
                return None

            if len(muxed_parts) == 1:
                self._remux_copy(info, muxed_parts[0], final)
            else:
                self._concat_segments(info, muxed_parts, final)

            # Write a small session info file
            self._write_session_info(session, final)
        except Exception as exc:
            log.exception("Finalize failed: %s", exc)
            for seg in self._segments:
                if seg.video_path.is_file() and seg.video_path.stat().st_size > 1024:
                    # Use custom name even for the emergency fallback, clearly marked
                    fallback_stem = (self._safe_stem(custom_name) if custom_name else "recording") + "_recovered"
                    fallback = session / f"{fallback_stem}.mkv"
                    try:
                        self._remux_copy(info, seg.video_path, fallback)
                        final = fallback
                        break
                    except Exception:
                        continue
            else:
                return None
        finally:
            for p in muxed_parts:
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            self._cleanup_segments()
            try:
                clean_stale_temp_files()
            except Exception:
                pass

        if final.is_file() and final.stat().st_size > 0:
            return final
        return None

    @staticmethod
    def _safe_stem(name: str) -> str:
        """Sanitize a user-supplied filename stem for use on Windows."""
        import re as _re
        # Remove characters illegal on Windows
        stem = _re.sub(r'[\\/:*?"<>|]', "_", name).strip()
        # Collapse repeated spaces/underscores; trim leading/trailing dots
        stem = _re.sub(r"\s+", " ", stem).strip(". ")
        return stem or "recording"

    def _write_session_info(self, session: Path, video: Path) -> None:
        try:
            start = self._session_start_dt
            end = self._session_end_dt or datetime.now()
            lines = [
                f"start: {start.isoformat(sep=' ', timespec='seconds') if start else 'n/a'}",
                f"end:   {end.isoformat(sep=' ', timespec='seconds')}",
                f"video: {video.name}",
                f"encoder: {self._encoder_used}",
                f"audio_mode: {self.settings.audio_mode}",
                f"mic_setting: {self.settings.mic_device or 'auto (prefer external)'}",
            ]
            (session / "session.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:
            log.debug("session.txt write failed: %s", exc)

    @staticmethod
    def _seg_has_audio(seg: _Segment) -> bool:
        return (
            seg.audio_path is not None
            and seg.audio_path.is_file()
            and seg.audio_path.stat().st_size > 1024
        )

    def _mux_segment(
        self,
        info: FFmpegInfo,
        seg: _Segment,
        dst: Path,
        *,
        force_silent_audio: bool = False,
    ) -> None:
        has_audio = self._seg_has_audio(seg)
        cmd = [str(info.path), "-y", "-hide_banner", "-i", str(seg.video_path)]
        if has_audio or force_silent_audio:
            if has_audio:
                cmd += ["-i", str(seg.audio_path)]
            else:
                # Match sibling segments that have audio so concat -c copy succeeds
                cmd += [
                    "-f",
                    "lavfi",
                    "-i",
                    f"anullsrc=channel_layout=stereo:sample_rate={self.settings.sample_rate}",
                ]
            cmd += [
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
            ]
            # apad: if audio ends early (device lost), keep the full video and
            # pad with silence; -shortest then ends at the (finite) video.
            af = "afftdn=nf=-25,apad" if (has_audio and self.settings.mic_noise_reduction) else "apad"
            cmd += ["-af", af]
            cmd += [
                "-b:a",
                f"{max(64, int(self.settings.audio_bitrate_kbps))}k",
                "-ar",
                str(self.settings.sample_rate),
                "-ac",
                "2",
                "-shortest",
            ]
        else:
            cmd += ["-map", "0:v:0", "-c:v", "copy", "-an"]

        if dst.suffix.lower() == ".mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(dst))
        self._run_simple(cmd)

    def _remux_copy(self, info: FFmpegInfo, src: Path, dst: Path) -> None:
        if src.resolve() == dst.resolve():
            return
        cmd = [str(info.path), "-y", "-hide_banner", "-i", str(src), "-c", "copy"]
        if dst.suffix.lower() == ".mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(dst))
        self._run_simple(cmd)
        try:
            src.unlink(missing_ok=True)
        except Exception:
            pass

    def _concat_segments(self, info: FFmpegInfo, paths: list[Path], dst: Path) -> None:
        list_file = temp_dir() / f"concat_{int(time.time() * 1000)}.txt"
        lines = []
        for p in paths:
            ap = p.resolve().as_posix().replace("'", r"'\''")
            lines.append(f"file '{ap}'")
        list_file.write_text("\n".join(lines), encoding="utf-8")
        try:
            cmd = [
                str(info.path),
                "-y",
                "-hide_banner",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c",
                "copy",
            ]
            if dst.suffix.lower() == ".mp4":
                cmd += ["-movflags", "+faststart"]
            cmd.append(str(dst))
            self._run_simple(cmd)
        finally:
            try:
                list_file.unlink(missing_ok=True)
            except Exception:
                pass

    def _run_simple(self, cmd: list[str], timeout: float = 600) -> None:
        creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # type: ignore[attr-defined]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creation,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"FFmpeg failed ({proc.returncode}): {(proc.stderr or '')[-800:]}"
            )

    def _cleanup_segments(self) -> None:
        for s in self._segments:
            for p in (s.video_path, s.audio_path):
                if p is None:
                    continue
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
        self._segments.clear()

    def _build_video_cmd(
        self, info: FFmpegInfo, out: Path, encoder_override: str = ""
    ) -> list[str]:
        s = self.settings
        ox, oy, w, h = resolve_capture_geometry(
            s.capture_mode,
            s.monitor_index,
            (s.region_x, s.region_y, s.region_w, s.region_h),
        )
        fps = max(1, min(120, int(s.framerate)))
        encoder = encoder_override or pick_video_encoder(
            s.video_codec, s.use_hardware_encode, info
        )
        self._encoder_used = encoder
        q = QUALITY_PRESETS.get(s.quality, QUALITY_PRESETS["high"])

        cmd: list[str] = [
            str(info.path),
            "-y",
            "-hide_banner",
            "-loglevel",
            "info",
            "-rtbufsize",
            s.rtbufsize,
            "-f",
            "gdigrab",
            "-framerate",
            str(fps),
            "-offset_x",
            str(ox),
            "-offset_y",
            str(oy),
            "-video_size",
            f"{w}x{h}",
            "-draw_mouse",
            "1" if s.draw_mouse and s.show_cursor else "0",
            "-i",
            "desktop",
        ]

        scale = self._scale_filter(w, h, s)
        if scale:
            cmd += ["-vf", scale]

        cmd += self._video_encode_args(encoder, q, s)
        cmd += [
            "-an",
            "-fps_mode",
            "cfr",
            "-g",
            str(fps * 2),
            "-thread_queue_size",
            str(s.thread_queue_size),
            "-flush_packets",
            "1",
            str(out),
        ]
        return cmd

    def _scale_filter(self, src_w: int, src_h: int, s: Settings) -> str | None:
        mode = s.resolution_mode
        if mode == "native":
            return None
        if mode == "custom":
            tw, th = int(s.custom_width), int(s.custom_height)
        else:
            preset = RESOLUTION_PRESETS.get(mode)
            if not preset:
                return None
            tw, th = preset
        tw -= tw % 2
        th -= th % 2
        if tw == src_w and th == src_h:
            return None
        return (
            f"scale={tw}:{th}:force_original_aspect_ratio=decrease,"
            f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2"
        )

    def _video_encode_args(self, encoder: str, q: dict, s: Settings) -> list[str]:
        args = ["-c:v", encoder, "-pix_fmt", "yuv420p"]

        if encoder == "h264_nvenc":
            args += [
                "-preset",
                q.get("nvenc_preset", "p5"),
                "-tune",
                "hq",
                "-rc",
                "vbr",
                "-cq",
                str(q.get("cq", 21)),
                "-b:v",
                "0",
                "-profile:v",
                "high",
            ]
        elif encoder == "h264_qsv":
            args += [
                "-global_quality",
                str(q.get("cq", 21)),
                "-preset",
                "medium",
            ]
        elif encoder == "h264_amf":
            args += [
                "-quality",
                "quality",
                "-rc",
                "cqp",
                "-qp_i",
                str(q.get("cq", 21)),
                "-qp_p",
                str(q.get("cq", 21)),
            ]
        else:
            args += [
                "-preset",
                q.get("x264_preset", "fast"),
                "-crf",
                str(q.get("crf", 18)),
                "-profile:v",
                "high",
            ]

        if s.bitrate_mode == "bitrate":
            br = max(1000, int(s.video_bitrate_kbps))
            args += [
                "-b:v",
                f"{br}k",
                "-maxrate",
                f"{int(br * 1.5)}k",
                "-bufsize",
                f"{br * 2}k",
            ]
        return args

    def _set_state(
        self,
        state: RecorderState,
        message: str = "",
        error: str = "",
        output_path: str = "",
        encoder: str = "",
    ) -> None:
        self._state = state
        elapsed = self._elapsed_offset
        if state == RecorderState.RECORDING and self._segment_started:
            elapsed += max(0.0, time.monotonic() - self._segment_started)
        self._emit(
            RecorderStatus(
                state=state,
                elapsed_sec=elapsed,
                output_path=output_path or str(self._final_path or ""),
                message=message,
                fps=self._last_fps,
                encoder=encoder or self._encoder_used,
                error=error,
            )
        )

    def _emit(self, status: RecorderStatus) -> None:
        try:
            self.on_status(status)
        except Exception:
            log.exception("status callback failed")
