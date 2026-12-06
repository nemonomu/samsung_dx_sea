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
if "%~1"=="" (
    set "BESTBUY_FULL_COLLECTION_RECEIPT=1"
    set "PYTHONPATH=%~dp0..\..;%PYTHONPATH%"
    "%DRYER_PYTHON%" -B -m bestbuy.step17_dryer --main-limit 300 --bsr-limit 100
) else (
    "%DRYER_PYTHON%" -B -m bestbuy.step17_dryer %*
)
set "DRYER_EXIT=%ERRORLEVEL%"
"%DRYER_PYTHON%" -X utf8 "%~dp0..\..\common\sea_telegram.py" "%~dp0." BestBuy DRYER "%DRYER_EXIT%"
popd
endlocal & exit /b %DRYER_EXIT%
