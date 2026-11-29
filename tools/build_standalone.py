"""Build a standalone zero-install Screenme Windows zip (with bundled FFmpeg)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.3.0"
DIST_NAME = f"Screenme-standalone-v{VERSION}-win64"


def main() -> int:
    ffmpeg = ROOT / "bin" / "ffmpeg.exe"
    ffprobe = ROOT / "bin" / "ffprobe.exe"
    if not ffmpeg.is_file():
        print("ERROR: bin/ffmpeg.exe not found. Run: python tools/download_ffmpeg.py", file=sys.stderr)
        return 1

    # Prefer project .venv python if available (avoids bundling unrelated global packages)
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    py = str(venv_py) if venv_py.is_file() else sys.executable

    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    bundle_dir = dist_dir / "Screenme"
    zip_path = dist_dir / f"{DIST_NAME}.zip"

    for d in (build_dir, dist_dir):
        if d.exists():
            shutil.rmtree(d)

    cmd = [
        py,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "Screenme",
        "--icon",
        str(ROOT / "assets" / "screenme.ico"),
        "--specpath",
        str(build_dir),
        "--paths",
        str(ROOT),
        "--collect-all",
        "soundcard",
        "--collect-all",
        "_sounddevice_data",
        "--collect-submodules",
        "pynput",
        "--hidden-import",
        "_cffi_backend",
        "--hidden-import",
        "sounddevice",
        str(ROOT / "app" / "main.py"),
    ]
    print("Running PyInstaller...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0 or not (bundle_dir / "Screenme.exe").is_file():
        print("ERROR: PyInstaller build failed", file=sys.stderr)
        return 1

    # Bundle FFmpeg binaries alongside Screenme.exe so bin_dir() resolves them
    out_bin = bundle_dir / "bin"
    out_bin.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ffmpeg, out_bin / "ffmpeg.exe")
    if ffprobe.is_file():
        shutil.copy2(ffprobe, out_bin / "ffprobe.exe")

    for doc in ("LICENSE", "PORTABLE_README.txt", "README.md"):
        src = ROOT / doc
        if src.is_file():
            shutil.copy2(src, bundle_dir / doc)

    # Create final distributable zip
    print(f"Creating archive: {zip_path}")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in sorted(bundle_dir.rglob("*")):
            if file.is_file():
                arcname = Path("Screenme") / file.relative_to(bundle_dir)
                zf.write(file, arcname=str(arcname))

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"OK -> {zip_path} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
