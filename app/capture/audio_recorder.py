"""Microphone + system (loopback) capture via soundcard → WAV."""

from __future__ import annotations

import logging
import re
import threading
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("screenme.audio")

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


def pick_preferred_microphone(sc, preferred_name: str = ""):
    """
    Choose the mic to use for this recording session.
    - Explicit user choice in settings is honored when it still exists.
    - Otherwise: external mic only if any external is connected (never fall back
      to built-in while an external is present).
    - If no external: use default / first available built-in.
    """
    mics = list(sc.all_microphones(include_loopback=False))
    if not mics:
        return None

    preferred_name = (preferred_name or "").strip()
    # User pinned a specific device in settings
    if preferred_name and preferred_name.lower() not in {"", "auto", "default"}:
        for m in mics:
            if preferred_name.lower() in m.name.lower() or m.name.lower() in preferred_name.lower():
                log.info("Audio mic (user selected): %s", m.name)
                return m
        log.warning("Selected mic %r not found; auto-picking", preferred_name)

    default = None
    try:
        default = sc.default_microphone()
    except Exception:
        default = None
    default_name = default.name if default is not None else ""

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
        log.info(
            "Audio mic (external priority): %s  [ignored %d built-in]",
            chosen.name,
            len(mics) - len(external),
        )
        return chosen

    # No external → default or first
    if default is not None:
        log.info("Audio mic (default, no external found): %s", default.name)
        return default
    log.info("Audio mic (fallback): %s", mics[0].name)
    return mics[0]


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
        self._frames_written = 0
        self._active_mic_name: str = ""

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def active_mic_name(self) -> str:
        return self._active_mic_name

    def start(self, path: Path) -> None:
        if self.mode == "none":
            return
        self._path = path
        self._stop.clear()
        self._error = None
        self._frames_written = 0
        self._active_mic_name = ""
        self._thread = threading.Thread(
            target=self._run, name="screenme-audio", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 8.0) -> Path | None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None
        if self._path and self._path.is_file() and self._path.stat().st_size > 44:
            return self._path
        return None

    def _run(self) -> None:
        try:
            import soundcard as sc
        except ImportError as exc:
            self._error = f"soundcard not installed: {exc}"
            log.error(self._error)
            return

        mic_rec = None
        sys_rec = None
        try:
            if self.mode in ("mic", "both"):
                mic_rec = self._open_mic(sc)
            if self.mode in ("system", "both"):
                sys_rec = self._open_loopback(sc)

            if mic_rec is None and sys_rec is None:
                self._error = "No audio devices available for selected mode"
                log.error(self._error)
                return

            assert self._path is not None
            self._path.parent.mkdir(parents=True, exist_ok=True)

            with wave.open(str(self._path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)

                with self._maybe(mic_rec), self._maybe(sys_rec):
                    while not self._stop.is_set():
                        chunks = []
                        if mic_rec is not None:
                            try:
                                data = mic_rec.record(numframes=self.block_frames)
                                chunks.append(
                                    self._to_stereo(data) * self.mic_volume
                                )
                            except Exception as exc:
                                log.warning("mic read: %s", exc)
                        if sys_rec is not None:
                            try:
                                data = sys_rec.record(numframes=self.block_frames)
                                chunks.append(
                                    self._to_stereo(data) * self.system_volume
                                )
                            except Exception as exc:
                                log.warning("system read: %s", exc)

                        if not chunks:
                            continue
                        # Align all chunks to the shortest block to prevent
                        # A/V drift caused by variable device buffer sizes.
                        n = min(len(c) for c in chunks)
                        mixed = chunks[0][:n].copy()  # copy() avoids mutating source array
                        for c in chunks[1:]:
                            mixed += c[:n]  # in-place sum; each source already volume-scaled
                        # Hard-clip the combined signal so int16 never wraps
                        mixed = np.clip(mixed, -1.0, 1.0)
                        pcm = (mixed * 32767.0).astype(np.int16)
                        wf.writeframes(pcm.tobytes())
                        self._frames_written += len(pcm)
        except Exception as exc:
            self._error = str(exc)
            log.exception("Audio capture failed")


    def _open_mic(self, sc):
        chosen = pick_preferred_microphone(sc, self.mic_name)
        if chosen is None:
            log.warning("No microphones found")
            return None

        # Build a candidate list: preferred mic first, then others as fallback
        all_mics = list(sc.all_microphones(include_loopback=False))
        candidates = [chosen] + [m for m in all_mics if m.name != chosen.name]

        for mic in candidates:
            # Try stereo first; some devices report a non-extensible PCM format
            # that soundcard rejects with an AssertionError on channels=2.
            # Mono usually works in that case.
            for ch in (2, 1):
                try:
                    rec = mic.recorder(samplerate=self.sample_rate, channels=ch)
                    self._active_mic_name = mic.name
                    log.info(
                        "Using microphone: %s (%s, %s)",
                        mic.name,
                        "external" if is_external_mic(mic.name) else "built-in",
                        f"ch={ch}",
                    )
                    return rec
                except AssertionError:
                    # soundcard format assertion: device uses non-extensible PCM
                    log.warning(
                        "Mic %r rejected channels=%d (non-extensible PCM format); %s",
                        mic.name,
                        ch,
                        "retrying mono" if ch == 2 else "trying next mic",
                    )
                except Exception as exc:
                    log.warning("Mic %r open failed (ch=%d): %s", mic.name, ch, exc)
                    break  # Non-assertion error — don't retry different channels

        log.warning("All microphones failed to open; recording without mic audio")
        return None


    def _open_loopback(self, sc):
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

        if not loopbacks:
            try:
                spk = sc.default_speaker()
                mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
                log.info("Audio system (loopback via speaker): %s", spk.name)
                return mic.recorder(samplerate=self.sample_rate, channels=2)
            except Exception as exc:
                log.warning("Loopback open failed: %s", exc)
                return None

        chosen = None
        if self.system_name and self.system_name.lower() != "auto":
            for m in loopbacks:
                if self.system_name.lower() in m.name.lower():
                    chosen = m
                    break
        if chosen is None:
            chosen = loopbacks[0]
        log.info("Audio system loopback: %s", chosen.name)
        return chosen.recorder(samplerate=self.sample_rate, channels=2)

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

    class _maybe:
        def __init__(self, ctx):
            self.ctx = ctx

        def __enter__(self):
            if self.ctx is not None:
                return self.ctx.__enter__()
            return None

        def __exit__(self, *args):
            if self.ctx is not None:
                return self.ctx.__exit__(*args)
            return False
