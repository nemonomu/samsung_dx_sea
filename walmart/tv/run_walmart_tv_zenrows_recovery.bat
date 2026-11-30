@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  call "%~dp0run_walmart_tv.bat" --zenrows-recovery --resume-latest
) else (
  call "%~dp0run_walmart_tv.bat" --zenrows-recovery --resume "%~1"
)
exit /b %errorlevel%
