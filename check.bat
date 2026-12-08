@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "check.ps1"
echo.
echo Press any key to close...
pause >nul