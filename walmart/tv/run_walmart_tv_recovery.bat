@echo off
setlocal
cd /d "%~dp0"
echo Resuming latest Walmart US TV batch; completed results are preserved.
call "%~dp0run_walmart_tv.bat" --resume-latest
exit /b %errorlevel%
