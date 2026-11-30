@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_windows.ps1" %*
set "result=%errorlevel%"
echo Setup finished with exit code %result%.
pause
exit /b %result%
