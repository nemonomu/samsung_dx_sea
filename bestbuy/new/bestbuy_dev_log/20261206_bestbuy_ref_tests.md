# Best Buy REF Scrapling Backup Integration Log

## 2026-12-06 13:48 KST (UTC+09:00)

- **Target channel / product type / step / run root**:
  - Channel: Best Buy (`bestbuy/new`)
  - Product type: `REF` (Refrigerator) — default enabled for `REF` only via `DEFAULT_SCRAPLING_BACKUP_CATEGORIES = {"REF"}`
  - Steps covered: `01 main_list`, `03 bsr_list`, `08 detail_html`, `09 review20`, `10 availability_backfill`
  - Run root: `bestbuy/data/ref/{YYYYMMDD}` (isolated Scrapling browser profiles stored under `raw/*_scrapling_profile`)
- **Command / code path**:
  - `bestbuy/new/run_bestbuy_fullrun.bat REF` -> `bestbuy/bestbuy_orchestrator.py` -> `bestbuy/step00_scrapling_session.py` -> `bestbuy/step00_scrapling_worker.py` (`scrapling.fetchers.StealthySession`)
- **Key environment variables and request conditions**:
  - `BESTBUY_CATEGORY=REF`: enables Scrapling backup by default (`BESTBUY_SCRAPLING_BACKUP=1` in `run_bestbuy_fullrun.bat` and `scrapling_backup_enabled()`). Other categories (`TV`, `HHP`, `LDY`) remain DrissionPage-only unless explicitly opted in with `BESTBUY_SCRAPLING_BACKUP=1`.
  - `BESTBUY_BROWSER_BACKEND`: defaults to `drissionpage`; switched to `scrapling` automatically by `bestbuy_orchestrator.py` only after all primary attempts fail (excluding `permanent_graphql_error` on listing steps and user interrupts `130`).
  - `BESTBUY_SCRAPLING_DISABLE_HTTP2`: optional toggle (`0` by default; when `1`, passes `--disable-http2` to Chromium in `StealthySession`) for persistent `ERR_HTTP2_PROTOCOL_ERROR` stream resets.
  - `BESTBUY_SCRAPLING_REAL_CHROME`: defaults to `1` (tries installed Chrome first, falls back once to Patchright Chromium if Chrome launch fails).
- **Result**:
  - Offline verification:
    - `test_scrapling_backup.py`: 13/13 tests passed (`unittest`).
    - `test_listing_stage_retry.py`: 8/8 tests passed (`unittest`).
    - `test_detail_transport_recovery.py`: 18/18 tests passed (`unittest`).
    - `test_collection_recovery.py`: 38/38 tests passed (`unittest`).
    - `step00_scrapling_worker.py` import check against `scrapling==0.5.1` (`walmart/tv/.venv`): passed (`StealthySession` imported).
    - `test_interrupt_policy.py`: 5/6 passed; pre-existing failure in `test_fullrun_routes_interrupt_around_failure_notification` due to `call :notify_telegram 130` already present under `:interrupted` in `run_bestbuy_fullrun.bat`.
  - Live Best Buy `REF` run with `.scrapling-venv` was not executed in this offline/sandboxed environment.
- **Code files changed**:
  - `samsung_dx_sea-main/.gitignore`
  - `bestbuy/new/.gitignore`
  - `bestbuy/new/scrapling-requirements.lock`
  - `bestbuy/new/run_bestbuy_fullrun.bat`
  - `bestbuy/new/bestbuy/step00_scrapling_worker.py`
  - `bestbuy/new/bestbuy/step00_scrapling_session.py`
  - `bestbuy/new/bestbuy/step00_browser_session.py`
  - `bestbuy/new/bestbuy/step01_main_list.py`
  - `bestbuy/new/bestbuy/step08_collection_recovery.py`
  - `bestbuy/new/bestbuy/step08_availability_backfill.py`
  - `bestbuy/new/bestbuy/bestbuy_orchestrator.py`
  - `bestbuy/new/tests/test_scrapling_backup.py`
- **Interpretation and next recommended action**:
  - All existing Best Buy GraphQL payloads, parsers, validators, manifests, CSV outputs, and DB loading remain identical; only the browser transport switches to Scrapling `StealthySession` after primary DrissionPage retries exhaust.
  - Next: run `bby_ref_daily_task.bat` on the Windows runner to bootstrap `bestbuy/new/.scrapling-venv` and observe a live `REF` run; if HTTP/2 errors persist even inside Scrapling, test `set BESTBUY_SCRAPLING_DISABLE_HTTP2=1`.

## 2026-12-06 13:53 KST (UTC+09:00) — Resume Recovery `.bat` & `resume_env` Fix

- **Target channel / product type / step / run root**:
  - Channel: Best Buy (`bestbuy/new`)
  - Product type: `REF` (default) and any Best Buy category via `[CATEGORY] [RUN_FOLDER]`
  - Steps: `bestbuy.bestbuy_orchestrator --resume` (skips completed `main_list`/`main_targets`/`bsr_list`/`bsr_rank`/`final_targets`, resumes `detail_html` from `output/collection_status.json`, runs `availability_backfill`, `status_check`, `db_prepare`, `db_load`, `item_mst_load`)
  - Run root: `bestbuy/data/{category}/{yyyyMMdd[_N]}` (auto-selects newest today's folder)
- **Command / code path**:
  - `bestbuy/new/bby_ref_recovery_task.bat` -> `bestbuy/new/run_bestbuy_resume_recovery.bat` -> `python -m bestbuy.bestbuy_orchestrator --category <CATEGORY> --resume`
- **Key environment variables and request conditions**:
  - `BESTBUY_FORCE_STEP_ENV=1`, `BESTBUY_FORCE_RUN_PATH_ENV=1`, `BESTBUY_LOCAL_CLEANUP_SKIP=1` (preserve today's run folder during recovery)
  - `BESTBUY_BATCH_ID` recovered from `final_output.csv` / `partial_output.csv` / `bestbuy_final_targets.csv` / latest `fullrun_*.log` or `resume_recovery_*.log`
  - `BESTBUY_SCRAPLING_BACKUP=1` defaulted for `REF` with `:prepare_scrapling`
  - Fixed duplicate `"BESTBUY_DETAIL_RETRY_ONLY": "1"` in `Step(8, "detail_html").resume_env` so `resume_env` keeps `"BESTBUY_DETAIL_RETRY_ONLY": "0"` and `step08_collection_recovery` reuses completed `(sku, stage)` records while retrying any incomplete `detail`/`review`/`compare` stage.
- **Result**:
  - `test_scrapling_backup.py`: 16/16 tests passed (`unittest`).
  - `test_listing_stage_retry.py`: 8/8 tests passed (`unittest`).
  - `test_collection_recovery.py`: 38/38 tests passed (`unittest`).
- **Code files changed**:
  - `bestbuy/new/bestbuy/bestbuy_orchestrator.py`
  - `bestbuy/new/run_bestbuy_resume_recovery.bat`
  - `bestbuy/new/bby_ref_recovery_task.bat`
  - `bestbuy/new/tests/test_scrapling_backup.py`
- **Interpretation and next recommended action**:
  - When a `REF` run fails during `detail_html` after listings succeeded, running `bby_ref_recovery_task.bat` continues from the remaining SKUs without re-collecting `main_list`/`bsr_list`.

## 2026-12-06 all-category Scrapling backup

- Enabled default one-way Scrapling fallback for TV, HHP, REF, LDY and DRYER; listing failures switch without the outer stage-retry wait, and optional trending failures continue after the backup fails. The existing permanent GraphQL error guard remains in place.
- Full-run, resume and DRYER BATs prepare the same isolated Scrapling 0.5.1 environment. DRYER retries once after a non-interrupt failure; its arguments and collection limits are unchanged.
- Offline unittest: Scrapling backup 18, listing stage retry 8, DRYER 95 passed. DRYER used a ZenRows import stub because the package is unavailable in the test Python. No live collection or actual BAT execution was verified.
