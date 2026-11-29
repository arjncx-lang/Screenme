"""Microphone + system (loopback) capture via soundcard → WAV."""

from __future__ import annotations

import logging
import re
import threading
import time
import wave
from contextlib import contextmanager
from pathlib import Path

import numpy as np

log = logging.getLogger("screenme.audio")

# How long to wait before retrying after a device error (seconds)
_HOTPLUG_RETRY_DELAY = 1.5
# Max consecutive failures before giving up on a broken device until a new one appears
_HOTPLUG_MAX_FAILURES = 10
# How often to check if a better/default audio device was plugged in (seconds)
_DEVICE_PROBE_INTERVAL = 2.0
# Cooldown before re-trying an unopenable device while another stream is already active
_UNOPENABLE_COOLDOWN = 30.0


class _SafeWav:
    """Thread-safe WAV writer that can be closed from another thread, so a
    hung audio device can never leave an unfinalised (unreadable) file."""

    def __init__(self, path: Path, rate: int):
        self._lock = threading.Lock()
        self._wf: wave.Wave_write | None = wave.open(str(path), "wb")
        self._wf.setnchannels(2)
        self._wf.setsampwidth(2)
        self._wf.setframerate(rate)

    def writeframes(self, data: bytes) -> None:
        with self._lock:
            if self._wf is not None:
                self._wf.writeframes(data)

    def close(self) -> None:
        with self._lock:
            wf, self._wf = self._wf, None
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass


def _backoff(failures: int) -> float:
    """Retry delay that grows with consecutive failures but never gives up."""
    return min(10.0, _HOTPLUG_RETRY_DELAY * (1 + failures // 3))


@contextmanager
def com_thread_scope():
    """Initialise MTA COM on the current worker thread for soundcard calls."""
    com_ready = False
    try:
        import soundcard  # noqa: F401  (first import initialises COM on calling thread)
    except Exception:
        pass
    try:
        import ctypes

        hr = ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        com_ready = hr in (0, 1)  # S_OK / S_FALSE
    except Exception:
        ctypes = None  # type: ignore[assignment]
    try:
        yield
    finally:
        if com_ready and ctypes is not None:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass

# Names that almost always mean onboard / laptop mics
_BUILTIN_HINTS = (
    "realtek",
    "microphone array",
    "internal",
    "built-in",
    "builtin",
    "onboard",
    "laptop",
    "notebook",
    "integrated",
    "hd audio",
    "conexant",
    "cirrus",
    "intel smart sound",
    "sof-",
    "digital microphone",
    "dmic",
)

# Names that strongly suggest a plugged-in / external device
_EXTERNAL_HINTS = (
    "usb",
    "headset",
    "headphone",
    "bluetooth",
    "bt ",
    " airpods",
    "external",
    "wireless",
    "yeti",
    "blue snowball",
    "snowball",
    "rode",
    "hyperx",
    "fifine",
    "samson",
    "focusrite",
    "scarlett",
    "behringer",
    "jabra",
    "plantronics",
    "poly ",
    "corsair",
    "steelseries",
    "logitech",
    "razer",
    "sennheiser",
    "sony ",
    "bose",
    "shure",
    "audio-technica",
    "elgato",
    "wave:",
    "goxlr",
    "voicemeeter",
    "cable",
    "dongle",
    "adapter",
    "webcam",  # often external USB cams with mics
    "camera",
    "c920",
    "c922",
    "brio",
)


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def is_builtin_mic(name: str) -> bool:
    n = _norm(name)
    if not n:
        return True
    # Explicit external wins over weak builtin matches
    if any(h in n for h in _EXTERNAL_HINTS):
        return False
    return any(h in n for h in _BUILTIN_HINTS)


def is_external_mic(name: str) -> bool:
    n = _norm(name)
    if not n:
        return False
    if any(h in n for h in _EXTERNAL_HINTS):
        return True
    # Not matching known builtin patterns → treat as external (USB often has brand names only)
    return not is_builtin_mic(name)


def mic_priority_score(name: str, *, is_default: bool = False) -> int:
    """
    Higher = preferred.
    External mics always beat built-in. Default only breaks ties within the same class.
    """
    score = 0
    if is_external_mic(name):
        score += 1000
    if is_builtin_mic(name):
        score -= 500
    if is_default:
        score += 10
    # Prefer names that look like a dedicated mic over generic "microphone"
    n = _norm(name)
    if "array" in n:
        score -= 50
    if "usb" in n or "headset" in n:
        score += 30
    return score


def pick_preferred_microphone(
    sc,
    preferred_name: str = "",
    *,
    exclude_names: set[str] | None = None,
    quiet: bool = False,
):
    """
    Choose the mic to use for this recording session.
    - Explicit user choice in settings is honored when it still exists.
    - Otherwise: external mic only if any external is connected (never fall back
      to built-in while an external is present).
    - If no external: use default / first available built-in.
    """
    mics = list(sc.all_microphones(include_loopback=False))
    if exclude_names:
        mics = [m for m in mics if m.name not in exclude_names]
    if not mics:
        return None

    preferred_name = (preferred_name or "").strip()
    # User pinned a specific device in settings
    if preferred_name and preferred_name.lower() not in {"", "auto", "default"}:
        for m in mics:
            if preferred_name.lower() in m.name.lower() or m.name.lower() in preferred_name.lower():
                if not quiet:
                    log.info("Audio mic (user selected): %s", m.name)
                return m
        if not quiet:
            log.warning("Selected mic %r not found; auto-picking", preferred_name)

    default = None
    try:
        default = sc.default_microphone()
    except Exception:
        default = None
    default_name = default.name if default is not None else ""
    if exclude_names and default_name in exclude_names:
        default = None

    external = [m for m in mics if is_external_mic(m.name)]
    if external:
        # Priority: external only (ignore built-in while external is plugged in)
        ranked = sorted(
            external,
            key=lambda m: mic_priority_score(
                m.name, is_default=(m.name == default_name)
            ),
            reverse=True,
        )
        chosen = ranked[0]
        if not quiet:
            log.info(
                "Audio mic (external priority): %s  [ignored %d built-in]",
                chosen.name,
                len(mics) - len(external),
            )
        return chosen

    # No external → default or first
    if default is not None:
        if not quiet:
            log.info("Audio mic (default, no external found): %s", default.name)
        return default
    if not quiet:
        log.info("Audio mic (fallback): %s", mics[0].name)
    return mics[0]


def pick_preferred_loopback(
    sc,
    preferred_name: str = "",
    *,
    exclude_names: set[str] | None = None,
):
    """
    Choose the system loopback device to use:
    - Explicit user choice in settings is honored when present.
    - Otherwise: match Windows' current default speaker so switching to
      headphones/Bluetooth routes system audio from the active output.
    - Fallback: first available loopback device.
    """
    all_lb = [
        m
        for m in sc.all_microphones(include_loopback=True)
        if getattr(m, "isloopback", False)
    ]
    loopbacks = all_lb or [
        m
        for m in sc.all_microphones(include_loopback=True)
        if "loopback" in m.name.lower() or m.name.lower().startswith("speakers")
    ]
    if exclude_names:
        loopbacks = [m for m in loopbacks if m.name not in exclude_names]

    preferred_name = (preferred_name or "").strip()
    if preferred_name and preferred_name.lower() not in {"", "auto", "default"}:
        for m in loopbacks:
            if preferred_name.lower() in m.name.lower() or m.name.lower() in preferred_name.lower():
                return m

    default_spk = None
    try:
        default_spk = sc.default_speaker()
    except Exception:
        default_spk = None

    if default_spk is not None and (not exclude_names or default_spk.name not in exclude_names):
        spk_low = default_spk.name.lower()
        # Exact match first, then substring match against loopback devices
        for m in loopbacks:
            if m.name.lower() == spk_low:
                return m
        for m in loopbacks:
            if spk_low in m.name.lower() or m.name.lower() in spk_low:
                return m
        try:
            return sc.get_microphone(id=str(default_spk.name), include_loopback=True)
        except Exception:
            pass

    return loopbacks[0] if loopbacks else None


class DualAudioRecorder:
    """
    Stable dual-source audio for Windows:
    - Mic via soundcard (external preferred over built-in)
    - System via WASAPI loopback
    Mixes to stereo 16-bit WAV.
    """

    def __init__(
        self,
        mode: str = "both",
        sample_rate: int = 48000,
        mic_volume: float = 1.0,
        system_volume: float = 1.0,
        mic_name: str = "",
        system_name: str = "",
        block_frames: int = 1024,
    ):
        self.mode = (mode or "none").lower()
        self.sample_rate = int(sample_rate)
        self.mic_volume = float(mic_volume)
        self.system_volume = float(system_volume)
        self.mic_name = (mic_name or "").strip()
        self.system_name = (system_name or "").strip()
        self.block_frames = int(block_frames)

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._path: Path | None = None
        self._error: str | None = None
        self._t0: float | None = None
        self._wav: _SafeWav | None = None
        self._frames_written = 0
        self._active_mic_name: str = ""
        self._active_sys_name: str = ""
        self._mic_failures: int = 0
        self._sys_failures: int = 0
        self._failed_mic_name: str = ""
        self._failed_sys_name: str = ""
        self._mic_cooldown: dict[str, float] = {}
        self._sys_cooldown: dict[str, float] = {}

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def active_mic_name(self) -> str:
        return self._active_mic_name

    def start(self, path: Path, t0: float | None = None) -> None:
        """Begin capturing. *t0* (time.monotonic) is the instant the video
        timeline started; audio is padded with silence so both share that origin."""
        if self.mode == "none":
            return
        self._path = path
        self._t0 = t0
        self._stop.clear()
        self._error = None
        self._frames_written = 0
        self._active_mic_name = ""
        self._active_sys_name = ""
        self._mic_cooldown.clear()
        self._sys_cooldown.clear()
        self._thread = threading.Thread(
            target=self._run, name="screenme-audio", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 8.0) -> Path | None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                log.error("Audio thread stuck (device hung?); finalising WAV anyway")
                if self._wav is not None:
                    self._wav.close()
        self._thread = None
        if self._path and self._path.is_file() and self._path.stat().st_size > 44:
            return self._path
        return None

    @staticmethod
    def _exit_rec(rec) -> None:
        if rec is not None:
            try:
                rec.__exit__(None, None, None)
            except Exception:
                pass

    def _write_silence_to_sync(self, wf: _SafeWav, start_mono: float) -> None:
        """Pad WAV with silence when a real outage/recovery gap (> ~85 ms) occurs."""
        expected = int((time.monotonic() - start_mono) * self.sample_rate)
        deficit = expected - self._frames_written
        # Ignore small normal buffer jitter (< 4 blocks) to avoid micro-clicks
        if deficit < self.block_frames * 4:
            return
        max_chunk = self.sample_rate  # 1s max allocation per write
        while deficit > 0:
            n = min(deficit, max_chunk)
            wf.writeframes(np.zeros((n, 2), dtype=np.int16).tobytes())
            self._frames_written += n
            deficit -= n

    @staticmethod
    def _prune_cooldown(cooldown: dict[str, float], present: set[str], now: float) -> set[str]:
        """Drop expired or unplugged entries and return active cooldown device names."""
        expired = [n for n, until in cooldown.items() if n not in present or now >= until]
        for n in expired:
            cooldown.pop(n, None)
        return set(cooldown.keys())

    def _maybe_switch_mic(self, sc, current_rec):
        """Switch to a newly preferred mic (e.g. headphones plugged in) without dropping audio."""
        if self.mode not in ("mic", "both"):
            return current_rec
        now = time.monotonic()
        present = {m.name for m in sc.all_microphones(include_loopback=False)}
        excluded = self._prune_cooldown(self._mic_cooldown, present, now)

        preferred = pick_preferred_microphone(
            sc, self.mic_name, exclude_names=excluded, quiet=True
        )
        if preferred is None:
            return current_rec
        if current_rec is not None and preferred.name == self._active_mic_name:
            return current_rec

        # When hot-switching from an already-working mic, only switch if the
        # preferred mic itself opens cleanly (never fall back onto current_rec).
        new_rec = self._open_mic(
            sc,
            preferred=preferred,
            allow_fallback=(current_rec is None),
        )
        if new_rec is None:
            if current_rec is not None:
                self._mic_cooldown[preferred.name] = now + _UNOPENABLE_COOLDOWN
            return current_rec
        if current_rec is not None:
            log.info("Mic hot-plug switched → %s", self._active_mic_name)
            self._exit_rec(current_rec)
        else:
            log.info("Mic reconnected → %s", self._active_mic_name)
        self._mic_failures = 0
        self._failed_mic_name = ""
        return new_rec

    def _maybe_switch_loopback(self, sc, current_rec):
        """Switch to the active default speaker loopback if it changed."""
        if self.mode not in ("system", "both"):
            return current_rec
        now = time.monotonic()
        present = {
            m.name
            for m in sc.all_microphones(include_loopback=True)
            if getattr(m, "isloopback", False)
            or "loopback" in m.name.lower()
            or m.name.lower().startswith("speakers")
        }
        excluded = self._prune_cooldown(self._sys_cooldown, present, now)

        preferred = pick_preferred_loopback(
            sc, self.system_name, exclude_names=excluded
        )
        if preferred is None:
            return current_rec
        if current_rec is not None and preferred.name == self._active_sys_name:
            return current_rec

        new_rec = self._open_loopback(
            sc,
            preferred=preferred,
            allow_fallback=(current_rec is None),
        )
        if new_rec is None:
            if current_rec is not None:
                self._sys_cooldown[preferred.name] = now + _UNOPENABLE_COOLDOWN
            return current_rec
        if current_rec is not None:
            log.info("System loopback hot-plug switched → %s", self._active_sys_name)
            self._exit_rec(current_rec)
        else:
            log.info("System loopback reconnected → %s", self._active_sys_name)
        self._sys_failures = 0
        self._failed_sys_name = ""
        return new_rec

    def _run(self) -> None:
        # soundcard initialises COM only for the thread that first imports it,
        # so every later audio thread (resume, 2nd recording) must do it itself.
        with com_thread_scope():
            try:
                self._run_inner()
            except Exception as exc:
                self._error = str(exc)
                log.exception("Audio thread crashed")

    def _run_inner(self) -> None:
        try:
            import soundcard as sc
        except ImportError as exc:
            self._error = f"soundcard not installed: {exc}"
            log.error(self._error)
            return

        self._mic_failures = 0
        self._sys_failures = 0
        self._failed_mic_name = ""
        self._failed_sys_name = ""
        self._mic_cooldown.clear()
        self._sys_cooldown.clear()

        if self.mode not in ("mic", "system", "both"):
            return

        mic_rec = None
        sys_rec = None

        if self.mode in ("mic", "both"):
            mic_rec = self._open_mic(sc)
        if self.mode in ("system", "both"):
            sys_rec = self._open_loopback(sc)

        if mic_rec is None and sys_rec is None:
            log.warning(
                "No audio devices available at start for mode=%s; "
                "recording silence and waiting for device connection",
                self.mode,
            )

        assert self._path is not None
        self._path.parent.mkdir(parents=True, exist_ok=True)

        try:
            wf = _SafeWav(self._path, self.sample_rate)
            self._wav = wf
            try:
                start_mono = time.monotonic()
                if self._t0 is not None and 0 <= start_mono - self._t0 < 30:
                    start_mono = self._t0
                last_probe = time.monotonic()
                mic_retry_at = start_mono + _HOTPLUG_RETRY_DELAY if mic_rec is None else 0.0
                sys_retry_at = start_mono + _HOTPLUG_RETRY_DELAY if sys_rec is None else 0.0

                while not self._stop.is_set():
                    now = time.monotonic()
                    if now - last_probe >= _DEVICE_PROBE_INTERVAL:
                        last_probe = now
                        try:
                            mic_rec = self._maybe_switch_mic(sc, mic_rec)
                            sys_rec = self._maybe_switch_loopback(sc, sys_rec)
                        except Exception as exc:
                            log.debug("Periodic audio device probe failed: %s", exc)

                    # Non-blocking per-source retry when the other source is running
                    if (
                        mic_rec is None
                        and self.mode in ("mic", "both")
                        and now >= mic_retry_at
                    ):
                        mic_rec = self._open_mic(sc)
                        if mic_rec is not None:
                            log.info("Mic hot-plug: recovered → %s", self._active_mic_name)
                        else:
                            mic_retry_at = now + _HOTPLUG_RETRY_DELAY

                    if (
                        sys_rec is None
                        and self.mode in ("system", "both")
                        and now >= sys_retry_at
                    ):
                        sys_rec = self._open_loopback(sc)
                        if sys_rec is not None:
                            log.info("System loopback hot-plug: recovered → %s", self._active_sys_name)
                        else:
                            sys_retry_at = now + _HOTPLUG_RETRY_DELAY

                    chunks = []

                    # ── mic source ──────────────────────────────
                    if mic_rec is not None:
                        try:
                            data = mic_rec.record(numframes=self.block_frames)
                            stereo = self._to_stereo(data)
                            if self.mic_volume != 1.0:
                                stereo = stereo * self.mic_volume
                            chunks.append(stereo)
                            self._mic_failures = 0
                            self._failed_mic_name = ""
                        except Exception as exc:
                            self._mic_failures += 1
                            lost = self._active_mic_name
                            if self._mic_failures <= 3 or self._mic_failures % 20 == 0:
                                log.warning(
                                    "mic read error #%d: %s", self._mic_failures, exc
                                )
                            self._exit_rec(mic_rec)
                            mic_rec = None
                            self._active_mic_name = ""
                            # Never give up: back off, and retry immediately if the
                            # device disappears and comes back (cooldown is pruned).
                            delay = _backoff(self._mic_failures)
                            mic_retry_at = time.monotonic() + delay
                            if lost:
                                self._mic_cooldown[lost] = mic_retry_at

                    # ── system loopback source ───────────────────
                    if sys_rec is not None:
                        try:
                            data = sys_rec.record(numframes=self.block_frames)
                            stereo = self._to_stereo(data)
                            if self.system_volume != 1.0:
                                stereo = stereo * self.system_volume
                            chunks.append(stereo)
                            self._sys_failures = 0
                            self._failed_sys_name = ""
                        except Exception as exc:
                            self._sys_failures += 1
                            lost = self._active_sys_name
                            if self._sys_failures <= 3 or self._sys_failures % 20 == 0:
                                log.warning(
                                    "system read error #%d: %s", self._sys_failures, exc
                                )
                            self._exit_rec(sys_rec)
                            sys_rec = None
                            self._active_sys_name = ""
                            delay = _backoff(self._sys_failures)
                            sys_retry_at = time.monotonic() + delay
                            if lost:
                                self._sys_cooldown[lost] = sys_retry_at

                    # ── full outage: sleep briefly, pad silence, and re-probe ──
                    if mic_rec is None and sys_rec is None:
                        if self._stop.wait(timeout=_HOTPLUG_RETRY_DELAY):
                            break
                        self._write_silence_to_sync(wf, start_mono)
                        mic_rec = self._maybe_switch_mic(sc, None)
                        sys_rec = self._maybe_switch_loopback(sc, None)
                        last_probe = time.monotonic()
                        mic_retry_at = last_probe + _HOTPLUG_RETRY_DELAY
                        sys_retry_at = last_probe + _HOTPLUG_RETRY_DELAY
                        continue

                    if not chunks:
                        self._write_silence_to_sync(wf, start_mono)
                        continue

                    # Keep WAV timeline aligned if a recovery pause just happened
                    self._write_silence_to_sync(wf, start_mono)

                    # Align all chunks to the shortest block to prevent
                    # A/V drift caused by variable device buffer sizes.
                    n = min(len(c) for c in chunks)
                    mixed = chunks[0][:n].copy()
                    for c in chunks[1:]:
                        mixed += c[:n]
                    mixed = np.clip(mixed, -1.0, 1.0)
                    pcm = (mixed * 32767.0).astype(np.int16)
                    wf.writeframes(pcm.tobytes())
                    self._frames_written += len(pcm)
            finally:
                self._wav = None
                wf.close()
        except Exception as exc:
            self._error = str(exc)
            log.exception("Audio capture failed")
        finally:
            self._exit_rec(mic_rec)
            self._exit_rec(sys_rec)

    def _open_mic(self, sc, preferred=None, allow_fallback: bool = True):
        chosen = preferred or pick_preferred_microphone(sc, self.mic_name)
        if chosen is None:
            log.warning("No microphones found")
            return None

        if allow_fallback:
            all_mics = list(sc.all_microphones(include_loopback=False))
            candidates = [chosen] + [m for m in all_mics if m.name != chosen.name]
        else:
            candidates = [chosen]

        for mic in candidates:
            # Try stereo first; some devices report a non-extensible PCM format
            # that soundcard rejects with an AssertionError on channels=2.
            # Mono usually works in that case.
            for ch in (2, 1):
                rec = None
                try:
                    rec = mic.recorder(samplerate=self.sample_rate, channels=ch)
                    rec.__enter__()
                    self._active_mic_name = mic.name
                    log.info(
                        "Using microphone: %s (%s, %s)",
                        mic.name,
                        "external" if is_external_mic(mic.name) else "built-in",
                        f"ch={ch}",
                    )
                    return rec
                except AssertionError:
                    self._exit_rec(rec)
                    # soundcard format assertion: device uses non-extensible PCM
                    log.warning(
                        "Mic %r rejected channels=%d (non-extensible PCM format); %s",
                        mic.name,
                        ch,
                        "retrying mono" if ch == 2 else "trying next mic",
                    )
                except Exception as exc:
                    self._exit_rec(rec)
                    self._mic_cooldown[mic.name] = time.monotonic() + _UNOPENABLE_COOLDOWN
                    log.warning("Mic %r open failed (ch=%d): %s", mic.name, ch, exc)
                    break  # Non-assertion error — don't retry different channels
            else:
                self._mic_cooldown[mic.name] = time.monotonic() + _UNOPENABLE_COOLDOWN

        if allow_fallback:
            log.warning("All microphones failed to open; recording without mic audio")
        return None

    def _open_loopback(self, sc, preferred=None, allow_fallback: bool = True):
        chosen = preferred or pick_preferred_loopback(sc, self.system_name)
        if chosen is None:
            log.warning("No system loopback devices found")
            return None

        candidates = [chosen]
        if allow_fallback:
            all_lb = [
                m
                for m in sc.all_microphones(include_loopback=True)
                if getattr(m, "isloopback", False) and m.name != chosen.name
            ]
            candidates.extend(all_lb)

        for lb in candidates:
            for ch in (2, 1):
                rec = None
                try:
                    rec = lb.recorder(samplerate=self.sample_rate, channels=ch)
                    rec.__enter__()
                    self._active_sys_name = lb.name
                    log.info("Audio system loopback: %s (ch=%d)", lb.name, ch)
                    return rec
                except AssertionError:
                    self._exit_rec(rec)
                    log.warning(
                        "Loopback %r rejected channels=%d; %s",
                        lb.name,
                        ch,
                        "retrying mono" if ch == 2 else "trying next loopback",
                    )
                except Exception as exc:
                    self._exit_rec(rec)
                    self._sys_cooldown[lb.name] = time.monotonic() + _UNOPENABLE_COOLDOWN
                    log.warning("Loopback %r open failed (ch=%d): %s", lb.name, ch, exc)
                    break
            else:
                self._sys_cooldown[lb.name] = time.monotonic() + _UNOPENABLE_COOLDOWN
        return None

    @staticmethod
    def _to_stereo(data: np.ndarray) -> np.ndarray:
        arr = np.asarray(data, dtype=np.float32)
        if arr.ndim == 1:
            arr = np.stack([arr, arr], axis=1)
        elif arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        elif arr.shape[1] > 2:
            arr = arr[:, :2]
        return arr


