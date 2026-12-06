@echo off
setlocal EnableExtensions
set "RUN_INTERRUPTED=0"

rem Resume recovery for Best Buy:
rem   - Reuses today's existing run folder (e.g. bestbuy\data\ref\20261206[_N])
rem   - Skips completed listing steps (main_list, main_targets, bsr_list, bsr_rank, final_targets)
rem   - Resumes detail_html from already-collected SKUs in output\collection_status.json
rem   - Runs remaining downstream steps (availability_backfill, status_check, db_prepare, db_load, item_mst_load)
rem
rem Usage: run_bestbuy_resume_recovery.bat [CATEGORY] [RUN_FOLDER]
rem   CATEGORY   default REF
rem   RUN_FOLDER default = newest today's yyyyMMdd* folder under bestbuy\data\<category>

cd /d "%~dp0"

set "CATEGORY=%~1"
if "%CATEGORY%"=="" set "CATEGORY=REF"
set "CATEGORY=%CATEGORY:"=%"

for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "TODAY_DATE=%%i"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "RUN_TS=%%i"
for /f %%i in ('powershell -NoProfile -Command "'%CATEGORY%'.ToLowerInvariant()"') do set "CATEGORY_DIR=%%i"

set "RUN_FOLDER=%~2"
if "%RUN_FOLDER%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "$root = '%~dp0bestbuy\data\%CATEGORY_DIR%'; if (Test-Path -LiteralPath $root) { (Get-ChildItem -LiteralPath $root -Directory | Where-Object { $_.Name -match ('^' + '%TODAY_DATE%' + '(?:_\d+)?$') } | Sort-Object Name | Select-Object -Last 1).Name }"') do set "RUN_FOLDER=%%i"
)
if "%RUN_FOLDER%"=="" set "RUN_FOLDER=%TODAY_DATE%"

set "BESTBUY_CATEGORY=%CATEGORY%"
set "BESTBUY_RUN_DATE=%RUN_FOLDER%"
set "BESTBUY_RUN_ROOT=%~dp0bestbuy\data\%CATEGORY_DIR%\%RUN_FOLDER%"
set "BESTBUY_OUTPUT_ROOT=%BESTBUY_RUN_ROOT%\output"
set "BESTBUY_DETAIL_RUN_ROOT=%BESTBUY_RUN_ROOT%\detail"
set "BESTBUY_DETAIL_TARGET_CSV=%BESTBUY_OUTPUT_ROOT%\bestbuy_final_targets.csv"
set "BESTBUY_FINAL_OUTPUT_CSV=%BESTBUY_OUTPUT_ROOT%\final_output.csv"
set "BESTBUY_PRODUCT_LIST_OUTPUT=%BESTBUY_OUTPUT_ROOT%\bestbuy_product_list.csv"
set "BESTBUY_ITEM_MST_OUTPUT_CSV=%BESTBUY_OUTPUT_ROOT%\item_mst.csv"

set "BESTBUY_BATCH_ID="
for /f %%i in ('powershell -NoProfile -Command "$out = '%BESTBUY_OUTPUT_ROOT%'; $logs = '%BESTBUY_RUN_ROOT%\logs'; $batch = ''; foreach ($csv in @((Join-Path $out 'final_output.csv'), (Join-Path $out 'partial_output.csv'), (Join-Path $out 'bestbuy_final_targets.csv'))) { if (Test-Path -LiteralPath $csv) { try { $b = (Import-Csv -LiteralPath $csv | Select-Object -First 1).batch_id; if (-not [string]::IsNullOrWhiteSpace($b)) { $batch = $b.Trim(); break } } catch {} } }; if (-not $batch -and (Test-Path -LiteralPath $logs)) { $log = Get-ChildItem -LiteralPath $logs -Filter '*.log' | Where-Object { $_.Name -match '^(?:fullrun|resume_recovery)_' } | Sort-Object LastWriteTime | Select-Object -Last 1; if ($log) { $m = Select-String -LiteralPath $log.FullName -Pattern '^batch_id=(.+)$' | Select-Object -First 1; if ($m) { $batch = $m.Matches[0].Groups[1].Value.Trim() } } }; $batch"') do set "BESTBUY_BATCH_ID=%%i"
if "%BESTBUY_BATCH_ID%"=="" set "BESTBUY_BATCH_ID=b_%RUN_TS%"

set "BESTBUY_FORCE_STEP_ENV=1"
set "BESTBUY_FORCE_RUN_PATH_ENV=1"
set "BESTBUY_FETCH_MODE=zenrows"
set "BESTBUY_GRAPHQL_FETCH_MODE=zenrows"
set "BESTBUY_DETAIL_FETCH_MODE=zenrows"
set "BESTBUY_FETCH_SPONSORED_ENRICHMENT=0"
set "BESTBUY_DETAIL_FETCH_COMPARE=1"
if not defined BESTBUY_DETAIL_LIMIT set "BESTBUY_DETAIL_LIMIT=0"
if not defined BESTBUY_DETAIL_SKUS set "BESTBUY_DETAIL_SKUS="
set "BESTBUY_AVAILABILITY_BACKFILL_BATCH_ID=%BESTBUY_BATCH_ID%"
set "BESTBUY_AVAILABILITY_BACKFILL_FINAL_CSV=%BESTBUY_FINAL_OUTPUT_CSV%"
set "BESTBUY_AVAILABILITY_BACKFILL_DETAIL_ROWS_CSV=%BESTBUY_DETAIL_RUN_ROOT%\parsed\detail_enriched_rows.csv"
set "BESTBUY_AVAILABILITY_BACKFILL_ROOT=%BESTBUY_RUN_ROOT%\availability_backfill"
set "BESTBUY_AVAILABILITY_BACKFILL_CHUNK_SIZE=1"
set "BESTBUY_AVAILABILITY_BACKFILL_ALLOW_MULTI_SKU=0"
set "BESTBUY_AVAILABILITY_BACKFILL_CANDIDATE_MODE=all_rows"
set "BESTBUY_AVAILABILITY_BACKFILL_OVERWRITE=1"
set "BESTBUY_AVAILABILITY_BACKFILL_CLEAR_EXISTING_FIELDS=1"
set "BESTBUY_AVAILABILITY_BACKFILL_SKIP=0"
if not defined BESTBUY_AVAILABILITY_BACKFILL_LIMIT set "BESTBUY_AVAILABILITY_BACKFILL_LIMIT=0"
set "BESTBUY_DB_UPDATE_SIMILAR_ONLY=0"
set "BESTBUY_DB_UPDATE_AVAILABILITY_ONLY=0"
set "BESTBUY_DB_UPDATE_PROMOTION_ONLY=0"
set "BESTBUY_FULL_COLLECTION_RECEIPT=1"
set "BESTBUY_LOCAL_CLEANUP_SKIP=1"
set "PYTHONPATH=%~dp0..\..;%PYTHONPATH%"
if not defined BESTBUY_DB_LOAD_DRY_RUN set "BESTBUY_DB_LOAD_DRY_RUN=0"
if /I "%CATEGORY%"=="REF" if not defined BESTBUY_SCRAPLING_BACKUP set "BESTBUY_SCRAPLING_BACKUP=1"
if "%BESTBUY_SCRAPLING_BACKUP%"=="1" call :prepare_scrapling
set "PYTHONUNBUFFERED=1"

set "LOG_DIR=%BESTBUY_RUN_ROOT%\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "LOG_FILE=%LOG_DIR%\resume_recovery_%RUN_TS%.log"
set "BESTBUY_NOTIFY_LOG=%LOG_FILE%"

echo ==================================================
echo BestBuy %CATEGORY% RESUME recovery started
echo batch_id=%BESTBUY_BATCH_ID%
echo run_folder=%BESTBUY_RUN_DATE%
echo run_root=%BESTBUY_RUN_ROOT%
echo log=%LOG_FILE%
echo ==================================================
echo BestBuy %CATEGORY% RESUME recovery started > "%LOG_FILE%"
echo batch_id=%BESTBUY_BATCH_ID% >> "%LOG_FILE%"
echo run_folder=%BESTBUY_RUN_DATE% >> "%LOG_FILE%"
echo run_root=%BESTBUY_RUN_ROOT% >> "%LOG_FILE%"

echo [db_unlock] releasing stale DB locks
echo [db_unlock] releasing stale DB locks >> "%LOG_FILE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "& python -m bestbuy.db_unlock 2>&1 | Tee-Object -FilePath '%LOG_FILE%' -Append"

echo.
echo [resume] running incomplete steps from %BESTBUY_RUN_ROOT%
echo [resume] running incomplete steps from %BESTBUY_RUN_ROOT% >> "%LOG_FILE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "& python -m bestbuy.bestbuy_orchestrator --category '%CATEGORY%' --resume 2>&1 | Tee-Object -FilePath '%LOG_FILE%' -Append; exit $LASTEXITCODE"
set "STEP_EXIT=%ERRORLEVEL%"
if "%STEP_EXIT%"=="130" goto :interrupted
if "%STEP_EXIT%"=="-1073741510" goto :interrupted
if "%STEP_EXIT%"=="3221225786" goto :interrupted
if not "%STEP_EXIT%"=="0" goto :fail

echo ==================================================
echo BestBuy %CATEGORY% RESUME recovery completed
echo log=%LOG_FILE%
echo ==================================================
echo BestBuy %CATEGORY% RESUME recovery completed >> "%LOG_FILE%"
call :notify "success" "" "" 0
exit /b 0

:fail
echo.
echo BestBuy %CATEGORY% RESUME recovery failed. See log: %LOG_FILE%
echo BestBuy %CATEGORY% RESUME recovery failed >> "%LOG_FILE%"
call :notify "failed" "resume" "resume" "%STEP_EXIT%"
exit /b 1

:interrupted
set "RUN_INTERRUPTED=1"
echo.
echo [interrupt] BestBuy %CATEGORY% RESUME recovery stopped by Ctrl+C.
echo [interrupt] BestBuy %CATEGORY% RESUME recovery stopped by Ctrl+C. >> "%LOG_FILE%"
call :notify_telegram 130 "resume"
exit /b 130

:notify
set "BESTBUY_NOTIFY_STATUS=%~1"
set "BESTBUY_NOTIFY_FAILED_STEP_NAME=%~2"
set "BESTBUY_NOTIFY_FAILED_STEP=%~3"
set "BESTBUY_NOTIFY_LOG=%LOG_FILE%"
echo.
echo [notify] email_notify started status=%BESTBUY_NOTIFY_STATUS%
echo [notify] email_notify started status=%BESTBUY_NOTIFY_STATUS% >> "%LOG_FILE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "& python -m bestbuy.step16_email_notify 2>&1 | Tee-Object -FilePath '%LOG_FILE%' -Append; exit 0"
call :notify_telegram "%~4" "%~2"
echo [notify] email_notify completed
echo [notify] email_notify completed >> "%LOG_FILE%"
exit /b 0

:notify_telegram
if not "%BESTBUY_DB_LOAD_DRY_RUN%"=="1" python -X utf8 "%~dp0..\..\common\sea_telegram.py" "%~dp0." BestBuy "%CATEGORY%" "%~1" --step "%~2" --batch "%BESTBUY_BATCH_ID%" --log "%LOG_FILE%"
exit /b 0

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
