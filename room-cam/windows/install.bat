@echo off
setlocal
cd /d "%~dp0.."
title Room Cam - Install

where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed.
  echo Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^), then run this again.
  pause & exit /b 1
)

echo [1/3] Creating Python environment...
if not exist .venv py -3 -m venv .venv || (pause & exit /b 1)

echo [2/3] Installing packages...
.venv\Scripts\python -m pip install --upgrade pip >nul
.venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)

echo [3/3] Checking ffmpeg ^(needed for video clips^)...
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo ffmpeg not found - installing with winget...
  winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
  echo If that failed, Room Cam still works but saves motion PHOTOS instead of videos.
)

if not exist config.json (
  copy config.example.json config.json >nul
  echo.
  echo Created config.json - opening it now. Change "password", save and close Notepad.
  notepad config.json
)

echo.
echo Done! Next: run windows\start.bat to test, then windows\setup-autostart.bat
pause
