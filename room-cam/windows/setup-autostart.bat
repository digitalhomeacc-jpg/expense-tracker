@echo off
setlocal
cd /d "%~dp0"
title Room Cam - 24/7 setup

echo This will:
echo   1. Start Room Cam automatically (hidden) when you sign in to Windows
echo   2. Stop the laptop sleeping when plugged in, including with the lid closed
echo.
pause

schtasks /create /tn "Room Cam" /tr "wscript.exe \"%~dp0start-hidden.vbs\"" /sc onlogon /rl limited /f
if errorlevel 1 (echo Could not create the startup task. & pause & exit /b 1)

rem Plugged in (AC): never sleep / hibernate, closing the lid does nothing.
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

echo.
echo Done. Room Cam will start on its own after you sign in.
echo Start it now without rebooting?
choice /c YN /m "Start now"
if errorlevel 2 exit /b 0
wscript.exe "%~dp0start-hidden.vbs"
echo Started. Open http://localhost:8080 on this laptop to check.
pause
