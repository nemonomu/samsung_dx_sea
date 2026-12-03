@echo off
setlocal EnableExtensions
cd /d "%~dp0..\.."
set "PYTHONIOENCODING=utf-8"
if not defined AMAZON_TV_PYTHON set "AMAZON_TV_PYTHON=python"
if not defined AMAZON_SCRAPLING_BACKUP set "AMAZON_SCRAPLING_BACKUP=1"
set "SCRAPLING_READY=1"
if "%AMAZON_SCRAPLING_BACKUP%"=="1" call :prepare_scrapling
if /I "%~1"=="--check-env" call :check_primary
if /I "%~1"=="--check-env" if errorlevel 1 exit /b 1
if /I "%~1"=="--check-env" if "%SCRAPLING_READY%"=="0" exit /b 1
if /I "%~1"=="--check-env" exit /b 0
"%AMAZON_TV_PYTHON%" -u "%~dp0amazon_tv_crawl.py" %*
exit /b %errorlevel%

:prepare_scrapling
set "SCRAPLING_READY=0"
set "SCRAPLING_MANAGED=0"
if not defined AMAZON_SCRAPLING_PYTHON (
  set "AMAZON_SCRAPLING_PYTHON=%~dp0.scrapling-venv\Scripts\python.exe"
  set "SCRAPLING_MANAGED=1"
)
if not exist "%AMAZON_SCRAPLING_PYTHON%" if "%SCRAPLING_MANAGED%"=="1" (
  echo [SETUP] Preparing isolated Scrapling Python environment...
  "%AMAZON_TV_PYTHON%" -m venv "%~dp0.scrapling-venv"
)
if not exist "%AMAZON_SCRAPLING_PYTHON%" (
  echo [WARNING] Scrapling Python unavailable; primary crawler will continue. 1>&2
  exit /b 0
)
"%AMAZON_SCRAPLING_PYTHON%" -I -c "from importlib.metadata import version; from scrapling.fetchers import Fetcher; assert version('scrapling') == '0.5.1'" >nul 2>&1
if errorlevel 1 if "%SCRAPLING_MANAGED%"=="1" (
  echo [SETUP] Installing Scrapling 0.5.1 into its isolated environment...
  "%AMAZON_SCRAPLING_PYTHON%" -I -m pip --timeout 15 --retries 1 install -r "%~dp0scrapling-requirements.lock"
)
"%AMAZON_SCRAPLING_PYTHON%" -I -c "from importlib.metadata import version; from scrapling.fetchers import Fetcher; assert version('scrapling') == '0.5.1'" >nul 2>&1
if errorlevel 1 (
  echo [WARNING] Scrapling unavailable; primary crawler will continue without backup. 1>&2
) else (
  set "SCRAPLING_READY=1"
)
exit /b 0

:check_primary
"%AMAZON_TV_PYTHON%" -c "import sys, DrissionPage, selenium, psycopg2, lxml, pytz; print('Primary Python:', sys.version.split()[0])"
exit /b %errorlevel%
