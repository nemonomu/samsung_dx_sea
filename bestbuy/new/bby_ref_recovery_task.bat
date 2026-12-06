@echo off
setlocal EnableExtensions
cd /d "%~dp0"
call "%~dp0run_bestbuy_resume_recovery.bat" REF %*
exit /b %ERRORLEVEL%
