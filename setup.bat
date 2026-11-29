@echo off
setlocal
cd /d "%~dp0"

if exist ".python\pythonw.exe" (
  echo Portable Python runtime is already bundled in .python\
  echo No installation is needed -- launching run_screenme.bat...
  call run_screenme.bat
  exit /b %errorlevel%
)

echo ========================================
echo  Screenme setup (local Python + venv)
echo ========================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo ERROR: Python not found on PATH.
  echo Install Python 3.10+ from https://www.python.org/downloads/
  echo Make sure "Add python.exe to PATH" is checked.
  pause
  exit /b 1
)

python --version
echo.

if not exist "bin\ffmpeg.exe" (
  echo Downloading FFmpeg into bin\...
  python tools\download_ffmpeg.py
  if errorlevel 1 (
    echo WARNING: Automatic FFmpeg download failed. Copy ffmpeg.exe into bin\ manually or re-run tools\download_ffmpeg.py.
  )
  echo.
)

echo Creating virtual environment .venv ...
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 (
    echo Failed to create venv.
    pause
    exit /b 1
  )
)

echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo pip install failed.
  pause
  exit /b 1
)

echo.
echo Setup complete.
echo Double-click run_screenme.bat to start.
echo.
pause
