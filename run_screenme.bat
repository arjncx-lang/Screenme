@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m app.main
) else (
  where python >nul 2>&1
  if errorlevel 1 (
    echo Python not found. Run setup.bat first.
    pause
    exit /b 1
  )
  echo Tip: run setup.bat once for an isolated .venv
  python -m app.main
)

if errorlevel 1 (
  echo.
  echo Screenme exited with an error.
  echo If packages are missing, run setup.bat
  pause
)
