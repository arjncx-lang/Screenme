@echo off
setlocal
cd /d "%~dp0"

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
  echo WARNING: bin\ffmpeg.exe missing.
  echo Run:  python tools\download_ffmpeg.py
  echo Or place ffmpeg.exe into the bin\ folder.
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
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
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
