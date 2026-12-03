@echo off
cd /d "%~dp0.."
title Room Cam
rem Restarts automatically if Room Cam ever stops or crashes.
:loop
.venv\Scripts\python app.py
echo Room Cam stopped - restarting in 5 seconds (close this window to quit)...
timeout /t 5 /nobreak >nul
goto loop
