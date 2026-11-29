"""Build both Windows release archives (standalone .exe zip + Python portable zip)."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read_version() -> str:
    init_text = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    if m:
        return m.group(1)
    return "1.3.0"


def _copy_ffmpeg(bin_target: Path) -> None:
    ffmpeg = ROOT / "bin" / "ffmpeg.exe"
    ffprobe = ROOT / "bin" / "ffprobe.exe"
    bin_target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ffmpeg, bin_target / "ffmpeg.exe")
    if ffprobe.is_file():
        shutil.copy2(ffprobe, bin_target / "ffprobe.exe")


def _zip_folder(src_dir: Path, zip_path: Path, root_name: str = "Screenme") -> Path:
    print(f"Creating archive: {zip_path}")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in sorted(src_dir.rglob("*")):
            if file.is_file():
                arcname = Path(root_name) / file.relative_to(src_dir)
                zf.write(file, arcname=str(arcname))
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"OK -> {zip_path} ({size_mb:.1f} MB)")
    return zip_path


def build_standalone(version: str) -> Path:
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    py = str(venv_py) if venv_py.is_file() else sys.executable

    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    bundle_dir = dist_dir / "Screenme"
    zip_path = dist_dir / f"Screenme-standalone-v{version}-win64.zip"

    for d in (build_dir, bundle_dir):
        if d.exists():
            shutil.rmtree(d)
    dist_dir.mkdir(parents=True, exist_ok=True)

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
        raise RuntimeError("PyInstaller build failed")

    _copy_ffmpeg(bundle_dir / "bin")
    for doc in ("LICENSE", "PORTABLE_README.txt", "README.md"):
        src = ROOT / doc
        if src.is_file():
            shutil.copy2(src, bundle_dir / doc)

    return _zip_folder(bundle_dir, zip_path)


def build_portable(version: str) -> Path:
    """Package pure Python source + .bat launchers + FFmpeg (no custom .exe)."""
    dist_dir = ROOT / "dist"
    stage_dir = ROOT / "portable_build" / "Screenme"
    zip_path = dist_dir / f"Screenme-portable-v{version}.zip"

    if stage_dir.parent.exists():
        shutil.rmtree(stage_dir.parent)
    stage_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    skip_names = {"__pycache__", ".pytest_cache"}
    for folder in ("app", "assets", "tools"):
        src_folder = ROOT / folder
        if not src_folder.is_dir():
            continue
        for item in src_folder.rglob("*"):
            if any(part in skip_names for part in item.parts) or item.suffix in {".pyc", ".pyo"}:
                continue
            if item.is_file():
                rel = item.relative_to(ROOT)
                dst = stage_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dst)

    for root_file in (
        "LICENSE",
        "PORTABLE_README.txt",
        "README.md",
        "pyproject.toml",
        "requirements.txt",
        "run_screenme.bat",
        "setup.bat",
    ):
        src = ROOT / root_file
        if src.is_file():
            shutil.copy2(src, stage_dir / root_file)

    _copy_ffmpeg(stage_dir / "bin")
    return _zip_folder(stage_dir, zip_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Screenme Windows release zips")
    parser.add_argument("--standalone-only", action="store_true", help="Only build standalone .exe zip")
    parser.add_argument("--portable-only", action="store_true", help="Only build Python portable zip")
    parser.add_argument("--version", default="", help="Override version (default: from app/__init__.py)")
    args = parser.parse_args()

    ffmpeg = ROOT / "bin" / "ffmpeg.exe"
    if not ffmpeg.is_file():
        print("ERROR: bin/ffmpeg.exe not found. Run: python tools/download_ffmpeg.py", file=sys.stderr)
        return 1

    version = args.version.lstrip("v") or _read_version()
    if not args.portable_only:
        build_standalone(version)
    if not args.standalone_only:
        build_portable(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
