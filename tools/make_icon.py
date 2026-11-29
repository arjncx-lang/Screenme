"""Regenerate assets/screenme.png and assets/screenme.ico from the code-drawn logo."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main() -> int:
    from PySide6.QtGui import QGuiApplication

    from app.ui.icons import logo_image

    _app = QGuiApplication([])
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    img = logo_image(256)
    ok_png = img.save(str(out / "screenme.png"))
    ok_ico = img.save(str(out / "screenme.ico"))
    print(f"png={ok_png} ico={ok_ico} -> {out}")
    return 0 if ok_png and ok_ico else 1


if __name__ == "__main__":
    raise SystemExit(main())
