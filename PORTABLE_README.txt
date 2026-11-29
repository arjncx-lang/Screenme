Screenme - Windows release packages
===================================

Option A: Standalone zip (Screenme-standalone-v*-win64.zip)
- No Python or FFmpeg install needed
- Unzip anywhere and double-click Screenme.exe

Option B: Portable Python + .bat zip (Screenme-portable-v*.zip)
- Pure Python source + .bat launchers + FFmpeg (no unsigned Screenme.exe)
- Requires Windows 10/11 + Python 3.10+ on PATH
- First time: double-click setup.bat (creates .venv and installs deps)
- Run: double-click run_screenme.bat

Bundled in both zips
- FFmpeg + FFprobe (bin\ffmpeg.exe, bin\ffprobe.exe)
- LICENSE

Outputs
- Recordings:  %USERPROFILE%\Videos\Screenme\
- Idle shots:  %USERPROFILE%\Pictures\Screenme\
- Settings:    %USERPROFILE%\.screenme\

All processing is local. Nothing is uploaded by Screenme.
