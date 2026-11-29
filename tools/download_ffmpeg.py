"""Download FFmpeg essentials into Screenme/bin."""

from __future__ import annotations

import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"


def main() -> int:
    BIN.mkdir(parents=True, exist_ok=True)
    target = BIN / "ffmpeg.exe"
    print(f"Downloading FFmpeg essentials...\n  {URL}")
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        zip_path = td_path / "ffmpeg.zip"
        urllib.request.urlretrieve(URL, zip_path)  # noqa: S310
        print("Extracting...")
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(td_path / "out")
        ffmpeg = next((td_path / "out").rglob("ffmpeg.exe"), None)
        ffprobe = next((td_path / "out").rglob("ffprobe.exe"), None)
        if not ffmpeg:
            print("ERROR: ffmpeg.exe not found in archive", file=sys.stderr)
            return 1
        shutil.copy2(ffmpeg, target)
        if ffprobe:
            shutil.copy2(ffprobe, BIN / "ffprobe.exe")
    print(f"OK -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
