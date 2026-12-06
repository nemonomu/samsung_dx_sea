@echo off
setlocal EnableExtensions
pushd "%~dp0"
if errorlevel 1 exit /b 1
set "BESTBUY_CATEGORY=DRYER"
set "BESTBUY_URL_SOURCE=default"
set "BESTBUY_LISTING_COLLECTION_MODE=browser_graphql"
set "BESTBUY_DETAIL_FETCH_MODE=browser_graphql"
set "BESTBUY_DETAIL_PDP_FALLBACK=0"
set "BESTBUY_BROWSER_GRAPHQL_HEADLESS=0"
set "BESTBUY_DETAIL_BROWSER_GRAPHQL_HEADLESS=0"
set "PYTHONUNBUFFERED=1"
set "DRYER_PYTHON=python"
if defined BESTBUY_PYTHON set "DRYER_PYTHON=%BESTBUY_PYTHON%"
if not defined BESTBUY_SCRAPLING_BACKUP set "BESTBUY_SCRAPLING_BACKUP=1"
if "%BESTBUY_SCRAPLING_BACKUP%"=="1" call :prepare_scrapling
call :run_dryer %*
set "DRYER_EXIT=%ERRORLEVEL%"
if "%DRYER_EXIT%"=="130" goto :done
if "%DRYER_EXIT%"=="-1073741510" goto :done
if "%DRYER_EXIT%"=="3221225786" goto :done
if "%DRYER_EXIT%"=="0" goto :done
if not "%BESTBUY_SCRAPLING_BACKUP%"=="1" goto :done
if /I "%BESTBUY_BROWSER_BACKEND%"=="scrapling" goto :done
echo [scrapling_backup] DRYER primary failed; retrying with Scrapling
set "BESTBUY_BROWSER_BACKEND=scrapling"
call :run_dryer %*
set "DRYER_EXIT=%ERRORLEVEL%"
:done
"%DRYER_PYTHON%" -X utf8 "%~dp0..\..\common\sea_telegram.py" "%~dp0." BestBuy DRYER "%DRYER_EXIT%"
popd
endlocal & exit /b %DRYER_EXIT%

:run_dryer
if "%~1"=="" (
    set "BESTBUY_FULL_COLLECTION_RECEIPT=1"
    set "PYTHONPATH=%~dp0..\..;%PYTHONPATH%"
    "%DRYER_PYTHON%" -B -m bestbuy.step17_dryer --main-limit 300 --bsr-limit 100
) else (
    "%DRYER_PYTHON%" -B -m bestbuy.step17_dryer %*
)
exit /b %ERRORLEVEL%

:prepare_scrapling
set "SCRAPLING_MANAGED=0"
if not defined BESTBUY_SCRAPLING_PYTHON (
  set "BESTBUY_SCRAPLING_PYTHON=%~dp0.scrapling-venv\Scripts\python.exe"
  set "SCRAPLING_MANAGED=1"
)
if not exist "%BESTBUY_SCRAPLING_PYTHON%" if "%SCRAPLING_MANAGED%"=="1" (
  echo [SETUP] Preparing isolated BestBuy Scrapling Python environment...
  python -m venv "%~dp0.scrapling-venv"
)
if not exist "%BESTBUY_SCRAPLING_PYTHON%" (
  echo [WARNING] BestBuy Scrapling Python unavailable; primary crawler will continue. 1>&2
  exit /b 0
)
"%BESTBUY_SCRAPLING_PYTHON%" -I -c "from importlib.metadata import version; from scrapling.fetchers import StealthySession; assert version('scrapling') == '0.5.1'" >nul 2>&1
if errorlevel 1 if "%SCRAPLING_MANAGED%"=="1" (
  echo [SETUP] Installing Scrapling 0.5.1 into BestBuy isolated environment...
  "%BESTBUY_SCRAPLING_PYTHON%" -I -m pip --timeout 15 --retries 1 install -r "%~dp0scrapling-requirements.lock"
)
"%BESTBUY_SCRAPLING_PYTHON%" -I -c "from importlib.metadata import version; from scrapling.fetchers import StealthySession; assert version('scrapling') == '0.5.1'" >nul 2>&1
if errorlevel 1 (
  echo [WARNING] BestBuy Scrapling unavailable; primary crawler will continue without backup. 1>&2
)
exit /b 0
