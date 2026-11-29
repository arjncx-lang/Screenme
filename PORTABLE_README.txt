Screenme - Windows release packages (both zero-install)
=======================================================

Option A: Standalone EXE zip (Screenme-standalone-v*-win64.zip)
- No Python or FFmpeg install needed
- Unzip anywhere and double-click Screenme.exe

Option B: Portable Python + .bat zip (Screenme-portable-v*.zip)
- No Python or FFmpeg install needed either — official signed Python runtime,
  all libraries, app\*.py source, and FFmpeg are bundled inside!
- Uses official python.org pythonw.exe instead of an unsigned PyInstaller .exe
  (ideal if Windows SmartScreen or corporate AV flags Screenme.exe)
- Unzip anywhere and double-click run_screenme.bat

Bundled in both zips
- FFmpeg + FFprobe (bin\ffmpeg.exe, bin\ffprobe.exe)
- LICENSE

Outputs
- Recordings:  %USERPROFILE%\Videos\Screenme\
- Idle shots:  %USERPROFILE%\Pictures\Screenme\
- Settings:    %USERPROFILE%\.screenme\

All processing is local. Nothing is uploaded by Screenme.
