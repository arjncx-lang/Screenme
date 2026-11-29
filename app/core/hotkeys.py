"""Global hotkeys via pynput."""

from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger("screenme.hotkeys")


class HotkeyManager:
    def __init__(self):
        self._listener = None
        self._bindings: dict[str, Callable[[], None]] = {}
        self._lock = threading.Lock()

    def register(self, combination: str, callback: Callable[[], None]) -> None:
        if not combination:
            return
        with self._lock:
            self._bindings[combination.strip().lower()] = callback

    def clear(self) -> None:
        with self._lock:
            self._bindings.clear()

    def start(self) -> bool:
        self.stop()
        try:
            from pynput import keyboard
        except ImportError:
            log.warning("pynput not installed; global hotkeys disabled")
            return False

        # Map our settings strings to pynput GlobalHotKeys format
        # Already in form like <ctrl>+<shift>+r
        mapping = {}
        with self._lock:
            for combo, cb in self._bindings.items():
                mapping[combo] = self._wrap(cb)

        if not mapping:
            return False

        try:
            self._listener = keyboard.GlobalHotKeys(mapping)
            self._listener.daemon = True
            self._listener.start()
            log.info("Global hotkeys active: %s", list(mapping.keys()))
            return True
        except Exception as exc:
            log.exception("Failed to start hotkeys: %s", exc)
            return False

    def stop(self) -> None:
        if self._listener:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    @staticmethod
    def _wrap(cb: Callable[[], None]) -> Callable[[], None]:
        def _inner():
            try:
                cb()
            except Exception:
                log.exception("hotkey callback error")

        return _inner
