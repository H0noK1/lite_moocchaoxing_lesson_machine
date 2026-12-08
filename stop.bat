@echo off
cd /d "%~dp0"
echo Closing browser and cleaning cache...
python "%~dp0stop.py"
ping -n 3 127.0.0.1 >nul