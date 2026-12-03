@echo off
cd /d "%~dp0.."
title Room Cam
rem Restarts automatically if Room Cam ever stops or crashes.
:loop
.venv\Scripts\python app.py
if errorlevel 2 if not errorlevel 3 goto already
echo Room Cam stopped - restarting in 5 seconds (close this window to quit)...
timeout /t 5 /nobreak >nul
goto loop

:already
echo.
echo Room Cam is ALREADY RUNNING (in another window or in the background).
echo You don't need to start it again. This window will close in 15 seconds.
timeout /t 15 >nul
exit /b
