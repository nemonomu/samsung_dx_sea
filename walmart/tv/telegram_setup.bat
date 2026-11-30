@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0walmart_telegram_setup.ps1"
set "result=%errorlevel%"
echo Telegram setup finished with exit code %result%.
pause
exit /b %result%
