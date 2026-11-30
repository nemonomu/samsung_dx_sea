@echo off
setlocal
cd /d "%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONIOENCODING=utf-8"
set "WMT_PYTHON="
if exist "%~dp0.venv\Scripts\python.exe" set "WMT_PYTHON=%~dp0.venv\Scripts\python.exe"
if not defined WMT_PYTHON (
  echo Walmart TV Python environment is missing. See README-walmart-tv-recovery.md. 1>&2
  if not defined WALMART_NO_PAUSE pause
  exit /b 2
)
"%WMT_PYTHON%" -u "%~dp0walmart_tv_config_check.py"
if errorlevel 1 (
  if not defined WALMART_NO_PAUSE pause
  exit /b 2
)
"%WMT_PYTHON%" -u "%~dp0wmart_tv_launcher.py" %*
set "result=%errorlevel%"
echo Walmart TV finished with exit code %result%. See recovery\walmart_tv_batches for batch status.
if not "%result%"=="0" if not defined WALMART_NO_PAUSE pause
exit /b %result%
