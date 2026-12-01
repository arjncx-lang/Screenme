"""Build both Windows zero-install release archives (.exe zip + bundled-Python .bat zip)."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EMBED_PY_VERSION = "3.13.1"
EMBED_PY_URL = (
    f"https://www.python.org/ftp/python/{EMBED_PY_VERSION}/"
    f"python-{EMBED_PY_VERSION}-embed-amd64.zip"
)
PORTABLE_DEPS = [
    "PySide6-Essentials>=6.6.0",
    "numpy>=1.26.0",
    "sounddevice>=0.4.6",
    "soundcard>=0.4.3",
    "pynput>=1.7.6",
]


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


def _ensure_embed_python_zip() -> Path:
    cache_dir = ROOT / "build" / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    zip_path = cache_dir / f"python-{EMBED_PY_VERSION}-embed-amd64.zip"
    if not zip_path.is_file() or zip_path.stat().st_size < 1_000_000:
        print(f"Downloading embeddable Python {EMBED_PY_VERSION}...\n  {EMBED_PY_URL}")
        urllib.request.urlretrieve(EMBED_PY_URL, zip_path)  # noqa: S310
    return zip_path


def build_standalone(version: str) -> Path:
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    py = str(venv_py) if venv_py.is_file() else sys.executable

    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    bundle_dir = dist_dir / "Screenme"
    zip_path = dist_dir / f"Screenme-standalone-v{version}-win64.zip"

    # Preserve build/cache while cleaning PyInstaller staging dirs
    for d in (build_dir / "Screenme", bundle_dir):
        if d.exists():
            shutil.rmtree(d)
    spec_file = build_dir / "Screenme.spec"
    if spec_file.exists():
        spec_file.unlink()
    build_dir.mkdir(parents=True, exist_ok=True)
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
    """Package Python source + .bat + official signed embeddable Python + FFmpeg."""
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    pip_py = str(venv_py) if venv_py.is_file() else sys.executable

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

    # Bundle official signed embeddable Python + pre-installed site-packages
    py_dir = stage_dir / ".python"
    py_dir.mkdir(parents=True, exist_ok=True)
    embed_zip = _ensure_embed_python_zip()
    print(f"Extracting embeddable Python into {py_dir}...")
    with zipfile.ZipFile(embed_zip, "r") as zf:
        zf.extractall(py_dir)

    pth_files = list(py_dir.glob("python*._pth"))
    if not pth_files:
        raise RuntimeError("python*._pth not found in embeddable archive")
    mm = "".join(EMBED_PY_VERSION.split(".")[:2])
    pth_files[0].write_text(
        f"python{mm}.zip\n.\n..\nLib\\site-packages\nimport site\n",
        encoding="ascii",
    )

    site_packages = py_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    print("Installing portable runtime dependencies into .python/Lib/site-packages...")
    subprocess.run(
        [
            pip_py,
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--upgrade",
            "--target",
            str(site_packages),
            # Wheels must match the bundled embeddable Python, not the build interpreter
            "--only-binary=:all:",
            "--platform",
            "win_amd64",
            "--implementation",
            "cp",
            "--python-version",
            ".".join(EMBED_PY_VERSION.split(".")[:2]),
            *PORTABLE_DEPS,
        ],
        check=True,
    )

    # Precompile app bytecode so first portable launch skips compiling app/*.py
    subprocess.run(
        [str(py_dir / "python.exe"), "-m", "compileall", "-q", str(stage_dir / "app")],
        check=True,
    )

    # Smoke-check isolated imports inside the staged embeddable runtime
    env = dict(os.environ, PYTHONNOUSERSITE="1")
    subprocess.run(
        [
            str(py_dir / "python.exe"),
            "-c",
            "import app.main, PySide6.QtWidgets, numpy, sounddevice, soundcard, pynput.keyboard",
        ],
        cwd=str(stage_dir),
        env=env,
        check=True,
    )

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
