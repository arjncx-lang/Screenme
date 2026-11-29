@echo off
setlocal
cd /d "%~dp0"

if exist ".python\pythonw.exe" (
  set "PYTHONNOUSERSITE=1"
  start "" ".python\pythonw.exe" -m app.main
  exit /b 0
)

if exist ".python\python.exe" (
  set "PYTHONNOUSERSITE=1"
  ".python\python.exe" -m app.main
  goto :check_err
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m app.main
  exit /b 0
)

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m app.main
  goto :check_err
)

where pythonw >nul 2>&1
if not errorlevel 1 (
  start "" pythonw -m app.main
  exit /b 0
)

where python >nul 2>&1
if errorlevel 1 (
  echo Python not found. Run setup.bat first.
  pause
  exit /b 1
)
echo Tip: run setup.bat once for an isolated .venv
python -m app.main

:check_err
if errorlevel 1 (
  echo.
  echo Screenme exited with an error.
  echo Check %USERPROFILE%\.screenme\screenme.log or run setup.bat
  pause
)
