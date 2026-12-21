@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ppt_com_probe.ps1" -Seconds 60 -WaitSeconds 30
echo.
pause
