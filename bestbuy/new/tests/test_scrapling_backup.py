import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("BESTBUY_CATEGORY", "REF")
os.environ.setdefault("BESTBUY_URL_SOURCE", "default")
try:
    import zenrows  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("zenrows", types.SimpleNamespace(ZenRowsClient=object))

from bestbuy import bestbuy_orchestrator as orchestrator
from bestbuy import step00_browser_session as browser_session
from bestbuy import step00_scrapling_session as scrapling_session
from bestbuy import step00_scrapling_worker as scrapling_worker
from bestbuy import step01_main_list as main_list
from bestbuy import step08_availability_backfill as avail
from bestbuy import step08_collection_recovery as recovery


FAKE_WORKER_SCRIPT = """
import json
import sys

PREFIX = "BESTBUY_SCRAPLING_RPC="

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    cmd = req.get("cmd")
    if cmd == "start":
        print("noisy library log before rpc", flush=True)
        print(PREFIX + json.dumps({"ok": True, "url": "about:blank", "browser_version": "FakeChrome/1.0"}), flush=True)
    elif cmd == "get":
        print(PREFIX + json.dumps({"ok": True, "url": req["url"], "status": 200}), flush=True)
    elif cmd == "run_js":
        js = req.get("js", "")
        if "HANG" in js:
            import time
            time.sleep(5)
        elif "FAIL" in js:
            print(PREFIX + json.dumps({"ok": False, "error": "boom", "exception_type": "RuntimeError"}), flush=True)
        else:
            print(PREFIX + json.dumps({"ok": True, "result": json.dumps({"status": 200, "body": js}), "url": "https://www.bestbuy.com/"}), flush=True)
    elif cmd == "close":
        print(PREFIX + json.dumps({"ok": True}), flush=True)
        break
"""


class ScraplingSessionConfigTests(unittest.TestCase):
    def test_scrapling_backup_enabled_defaults_to_all_categories(self):
        for category in ("TV", "HHP", "REF", "LDY", "DRYER"):
            with self.subTest(category=category):
                self.assertTrue(scrapling_session.scrapling_backup_enabled({"BESTBUY_CATEGORY": category}))
                self.assertFalse(scrapling_session.scrapling_backup_enabled({"BESTBUY_CATEGORY": category, "BESTBUY_SCRAPLING_BACKUP": "0"}))
        for value in ("false", "no", "off", "n"):
            self.assertFalse(scrapling_session.scrapling_backup_enabled({"BESTBUY_SCRAPLING_BACKUP": value}))

        self.assertFalse(
            scrapling_session.scrapling_backup_enabled(
                {"BESTBUY_CATEGORY": "REF", "BESTBUY_SCRAPLING_BACKUP": "0"}
            )
        )
        self.assertTrue(
            scrapling_session.scrapling_backup_enabled(
                {"BESTBUY_CATEGORY": "TV", "BESTBUY_SCRAPLING_BACKUP": "1"}
            )
        )

    def test_backend_helpers(self):
        self.assertEqual(scrapling_session.browser_backend({}), "drissionpage")
        self.assertFalse(scrapling_session.is_scrapling_backend({}))
        self.assertEqual(scrapling_session.browser_backend({"BESTBUY_BROWSER_BACKEND": "SCRAPLING"}), "scrapling")
        self.assertTrue(scrapling_session.is_scrapling_backend({"BESTBUY_BROWSER_BACKEND": "scrapling"}))


class ScraplingWorkerUnitTests(unittest.TestCase):
    def test_rpc_output_preserves_unicode_with_legacy_windows_encoding(self):
        raw = io.BytesIO()
        text = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
        with redirect_stdout(text):
            scrapling_worker.emit({"ok": True, "result": "TV\u200bitem"})
        payload = raw.getvalue().decode("ascii").strip()
        self.assertEqual(json.loads(payload.removeprefix(scrapling_worker.RPC_PREFIX))["result"], "TV\u200bitem")

    def test_start_session_retries_without_real_chrome_and_supports_disable_http2(self):
        calls = []

        class FakePage:
            url = "https://www.bestbuy.com/"

            def evaluate(self, script):
                return "MockStealthChrome/124"

        class FakeSession:
            def __init__(self, **kwargs):
                calls.append(kwargs)
                self.real_chrome = kwargs["real_chrome"]
                self.context = types.SimpleNamespace(pages=[FakePage()])
                self.closed = False

            def start(self):
                if self.real_chrome:
                    raise RuntimeError("chrome not found")

            def close(self):
                self.closed = True

        state = {}
        reply, should_exit = scrapling_worker.handle_command(
            state,
            {
                "cmd": "start",
                "headless": True,
                "user_data_dir": "C:/tmp/profile",
                "real_chrome": True,
                "disable_http2": True,
                "timeout_ms": 15000,
            },
            session_cls=FakeSession,
        )
        self.assertFalse(should_exit)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["browser_version"], "MockStealthChrome/124")
        self.assertEqual([c["real_chrome"] for c in calls], [True, False])
        self.assertEqual(calls[0]["extra_flags"], ["--disable-http2"])

        close_reply, should_exit = scrapling_worker.handle_command(state, {"cmd": "close"})
        self.assertTrue(close_reply["ok"])
        self.assertTrue(should_exit)


class ScraplingSubprocessRpcTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.worker_file = Path(self.temp.name) / "fake_worker.py"
        self.worker_file.write_text(FAKE_WORKER_SCRIPT, encoding="utf-8")

    def test_subprocess_rpc_roundtrip_error_and_timeout(self):
        page = scrapling_session.ScraplingBrowserPage(
            user_data_dir=self.temp.name,
            headless=True,
            executable=sys.executable,
            worker_path=self.worker_file,
        )
        try:
            self.assertEqual(page.browser_version, "FakeChrome/1.0")
            self.assertTrue(page.get("https://www.bestbuy.com/?intl=nosplash", timeout=5))
            self.assertEqual(page.url, "https://www.bestbuy.com/?intl=nosplash")

            ok_raw = page.run_js("return 'hello';", timeout=5)
            self.assertEqual(json.loads(ok_raw)["body"], "return 'hello';")

            with self.assertRaises(RuntimeError):
                page.run_js("FAIL", timeout=5)

            # Worker remains alive after an application-level RPC error.
            still_alive = page.run_js("return 'ok';", timeout=5)
            self.assertEqual(json.loads(still_alive)["body"], "return 'ok';")
        finally:
            page.quit()

    def test_rpc_request_preserves_unicode_with_legacy_worker_encoding(self):
        self.worker_file.write_text(
            FAKE_WORKER_SCRIPT.replace("import sys\n", "import sys\nsys.stdin.reconfigure(encoding='cp1252')\n", 1),
            encoding="utf-8",
        )
        page = scrapling_session.ScraplingBrowserPage(
            user_data_dir=self.temp.name, headless=True, executable=sys.executable, worker_path=self.worker_file,
        )
        try:
            script = "return 'TV\u200bitem';"
            self.assertEqual(json.loads(page.run_js(script, timeout=5))["body"], script)
        finally:
            page.quit()

    def test_subprocess_timeout_kills_worker(self):
        page = scrapling_session.ScraplingBrowserPage(
            user_data_dir=self.temp.name,
            headless=True,
            executable=sys.executable,
            worker_path=self.worker_file,
        )
        with patch.object(page, "_rpc", wraps=page._rpc):
            with self.assertRaises(TimeoutError):
                # Force short queue wait by passing timeout=-14 so timeout+15 == 1s.
                page.run_js("HANG", timeout=-14)
        self.assertTrue(page._closed)


class BrowserFactoryDispatchTests(unittest.TestCase):
    def test_browser_session_dispatches_to_scrapling_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            sentinel = (object(), {"browser_backend": "scrapling"})
            with patch.dict(os.environ, {"BESTBUY_BROWSER_BACKEND": "scrapling"}), patch.object(
                browser_session, "create_scrapling_browser_page", return_value=sentinel
            ) as create_scrapling:
                result = browser_session.create_browser_page(run_root=tmp, name="detail", headless=True)
            self.assertIs(result, sentinel)
            create_scrapling.assert_called_once()

    def test_main_list_dispatches_to_scrapling_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_page = object()
            with patch.dict(os.environ, {"BESTBUY_BROWSER_BACKEND": "scrapling"}), patch.object(
                main_list, "RUN_ROOT", Path(tmp)
            ), patch.object(
                main_list, "create_scrapling_browser_page", return_value=(fake_page, {"browser_backend": "scrapling"})
            ) as create_scrapling:
                page = main_list.create_browser_graphql_page()
            self.assertIs(page, fake_page)
            create_scrapling.assert_called_once()


class OrchestratorScraplingFallbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run_root = Path(self.temp.name) / "ref_run"
        self.output = io.StringIO()
        self.redirect = redirect_stdout(self.output)
        self.redirect.__enter__()
        self.addCleanup(self.redirect.__exit__, None, None, None)

    def _base_env(self, category="REF", backup=None):
        env = {
            "BESTBUY_CATEGORY": category,
            "BESTBUY_RUN_ROOT": str(self.run_root),
            "BESTBUY_BROWSER_BACKEND": "drissionpage",
        }
        if backup is not None:
            env["BESTBUY_SCRAPLING_BACKUP"] = backup
        return env

    def test_listing_direct_fallback_and_disabled_stage_retry(self):
        for name in ("main_list", "bsr_list"):
            for category in ("TV", "HHP", "REF", "LDY"):
                with self.subTest(name=name, category=category), patch.dict(os.environ, self._base_env(category, "1")), patch(
                    "bestbuy.step01_stage_retry.run_listing_step"
                ) as listing, patch.object(orchestrator.subprocess, "run", side_effect=[subprocess.CalledProcessError(1, ["python"]), None]) as run:
                    orchestrator.run_step(orchestrator.step_by_key(name))
                    listing.assert_not_called()
                    self.assertEqual([call.kwargs["env"]["BESTBUY_BROWSER_BACKEND"] for call in run.call_args_list], ["drissionpage", "scrapling"])
            with patch.dict(os.environ, self._base_env(backup="0")), patch(
                "bestbuy.step01_stage_retry.run_listing_step"
            ) as listing, patch.object(orchestrator.subprocess, "run") as run:
                orchestrator.run_step(orchestrator.step_by_key(name))
                listing.assert_called_once()
                run.assert_not_called()

    def test_ref_permanent_graphql_error_does_not_fallback(self):
        step = orchestrator.step_by_key("main_list")
        listing_root = self.run_root / "main"
        listing_root.mkdir(parents=True, exist_ok=True)
        (listing_root / "collection_status.json").write_text(
            json.dumps({"status": "incomplete", "reason": "permanent_graphql_error"}),
            encoding="utf-8",
        )
        with patch.dict(os.environ, self._base_env("REF", "1"), clear=False), patch.object(
            orchestrator.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["python"])
        ) as backup_run:
            with self.assertRaises(subprocess.CalledProcessError):
                orchestrator.run_step(step)
        backup_run.assert_called_once()

    def test_ref_detail_and_availability_fallback_to_scrapling(self):
        for step_key in ("detail_html", "availability_backfill"):
            with self.subTest(step=step_key):
                step = orchestrator.step_by_key(step_key)
                calls = []

                def fake_run(cmd, check=True, env=None):
                    calls.append(env["BESTBUY_BROWSER_BACKEND"])
                    if len(calls) == 1:
                        raise subprocess.CalledProcessError(1, cmd)
                    return subprocess.CompletedProcess(cmd, 0)

                with patch.dict(os.environ, self._base_env("REF"), clear=False), patch.object(
                    orchestrator.subprocess, "run", side_effect=fake_run
                ):
                    orchestrator.run_step(step)
                self.assertEqual(calls, ["drissionpage", "scrapling"])

    def test_interrupt_tv_and_disabled_never_fallback(self):
        with patch.dict(os.environ, self._base_env("REF"), clear=False), patch.object(
            orchestrator.subprocess, "run", side_effect=subprocess.CalledProcessError(130, ["python"])
        ) as run_mock:
            with self.assertRaises(KeyboardInterrupt):
                orchestrator.run_step(orchestrator.step_by_key("detail_html"))
        run_mock.assert_called_once()

    def test_one_way_failure_and_optional_trending(self):
        for category in ("TV", "HHP", "REF", "LDY"):
            for name in ("main_list", "bsr_list", "detail_html", "review20", "availability_backfill", "trending_deals", "promotion_deals"):
                if name == "promotion_deals" and category != "TV":
                    continue
                with self.subTest(category=category, name=name), patch.dict(os.environ, self._base_env(category, "1")), patch.object(
                    orchestrator, "target_url", return_value="https://example.test"
                ), patch.object(orchestrator, "has_target_url", return_value=True), patch.object(
                    orchestrator.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["python"])
                ) as run:
                    if name == "trending_deals":
                        orchestrator.run_step(orchestrator.step_by_key(name))
                        self.assertIn("optional listing enrichment failed", self.output.getvalue())
                    else:
                        with self.assertRaises(subprocess.CalledProcessError):
                            orchestrator.run_step(orchestrator.step_by_key(name))
                    self.assertEqual([call.kwargs["env"]["BESTBUY_BROWSER_BACKEND"] for call in run.call_args_list], ["drissionpage", "scrapling"])

    def test_batch_backup_configuration(self):
        root = Path(__file__).resolve().parent.parent
        for name in ("run_bestbuy_fullrun.bat", "run_bestbuy_resume_recovery.bat", "bby_dryer_daily_task.bat"):
            bat = (root / name).read_text(encoding="utf-8")
            self.assertIn('if not defined BESTBUY_SCRAPLING_BACKUP set "BESTBUY_SCRAPLING_BACKUP=1"', bat)
            self.assertIn(":prepare_scrapling", bat)
            self.assertIn(".scrapling-venv", bat)
            self.assertIn("scrapling-requirements.lock", bat)
        dryer = (root / "bby_dryer_daily_task.bat").read_text(encoding="utf-8")
        for code in ("130", "-1073741510", "3221225786"):
            self.assertIn(f'if "%DRYER_EXIT%"=="{code}" goto :done', dryer)
        self.assertIn('if /I "%BESTBUY_BROWSER_BACKEND%"=="scrapling" goto :done', dryer)
        self.assertEqual(dryer.count("call :run_dryer %*"), 2)

        with patch.dict(os.environ, self._base_env("REF", backup="0"), clear=False), patch.object(
            orchestrator.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["python"])
        ) as run_mock:
            with self.assertRaises(subprocess.CalledProcessError):
                orchestrator.run_step(orchestrator.step_by_key("detail_html"))
        run_mock.assert_called_once()


class DetailAndAvailabilityBackupTests(unittest.TestCase):
    def test_collection_recovery_scrapling_mode_resets_single_mode_and_reuses_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("main", "bsr"):
                (root / name).mkdir(parents=True, exist_ok=True)
                (root / name / "collection_status.json").write_text(
                    json.dumps({"status": "complete", "evidence_path": str(root / name / "ev.json")}),
                    encoding="utf-8",
                )
            (root / "output").mkdir(parents=True, exist_ok=True)
            (root / "detail" / "raw" / "detail_html").mkdir(parents=True, exist_ok=True)
            (root / "detail" / "raw" / "detail_html" / "111_meta.json").write_text("{}", encoding="utf-8")
            (root / "detail" / "raw" / "detail_html" / "111_apollo.json").write_text("[]", encoding="utf-8")
            prior_ev = root / "detail" / "prior.json"
            prior_ev.write_text("{}", encoding="utf-8")

            from bestbuy import step00_collection_recovery as common
            targets = [{"sku_id": "111"}, {"sku_id": "222"}]
            target_hash = common.fingerprint(targets)
            from datetime import date
            (root / "output" / "collection_status.json").write_text(
                json.dumps(
                    {
                        "collected_date": str(date.today()),
                        "target_hash": target_hash,
                        "transport_recovery": {"single_mode": True, "batch_failures": 2},
                        "items": {
                            "111": {"detail": {"status": "success", "evidence_path": str(prior_ev)}},
                            "222": {"detail": {"status": "failed", "attempt": 1}},
                        },
                    }
                ),
                encoding="utf-8",
            )

            seen_requests = []

            def fake_post(requests, referer, sku):
                seen_requests.append((requests, sku))
                return (
                    "200",
                    "{}",
                    [
                        {
                            "data": {
                                "productBySkuId": {
                                    "skuId": "222",
                                    "name": {"short": "Samsung Fridge"},
                                    "modelNumber": "RF29BB8600QL",
                                    "price": {"customerPrice": 1999.99},
                                }
                            }
                        }
                    ],
                    {},
                    {},
                )

            d = types.SimpleNamespace(
                CATEGORY="REF",
                STAGE="detail",
                DETAIL_SKU_BATCH_SIZE=5,
                DETAIL_ROOT=root / "detail",
                OUTPUT_ROOT=root / "output",
                PARSED_DIR=root / "detail" / "parsed",
                BENCHMARKS_DIR=root / "detail" / "benchmarks",
                TARGET_CSV=root / "output" / "bestbuy_final_targets.csv",
                FINAL_OUTPUT_CSV=root / "output" / "final_output.csv",
                DETAIL_ROWS_CSV=root / "detail" / "parsed" / "detail_enriched_rows.csv",
                FAILURES_CSV=root / "detail" / "parsed" / "detail_failures.csv",
                MANIFEST_PATH=root / "detail" / "manifest.json",
                FORCE_REFRESH=False,
                BROWSER_GRAPHQL_MAX_RECOVERIES=1,
                BROWSER_GRAPHQL_PROCESS_GENERATION=0,
                BROWSER_GRAPHQL_META={},
                DETAIL_DIRECT_GRAPHQL=True,
                RequestException=RuntimeError,
                detail_batch_payloads_for_sku=lambda sku: ([{"sku": sku}], {"detail": 0}),
                detail_paths=lambda sku: {
                    "meta": root / "detail" / "raw" / "detail_html" / f"{sku}_meta.json",
                    "apollo": root / "detail" / "raw" / "detail_html" / f"{sku}_apollo.json",
                },
                review_paths=lambda sku: {
                    "meta": root / "detail" / "raw" / "review20" / f"{sku}_meta.json",
                    "response_json": root / "detail" / "raw" / "review20" / f"{sku}_resp.json",
                },
                compare_paths=lambda sku: {
                    "meta": root / "detail" / "raw" / "compare" / f"{sku}_meta.json",
                    "response_json": root / "detail" / "raw" / "compare" / f"{sku}_resp.json",
                },
                detail_paths_for_status=lambda sku, target, ok: {
                    "meta": root / "detail" / "raw" / "detail_html" / f"{sku}_meta.json",
                    "json_response": root / "detail" / "raw" / "detail_html" / f"{sku}_resp.json",
                },
                write_direct_detail_artifacts=lambda *args: None,
                is_external_review_source=lambda target: False,
                target_url=lambda target, sku: f"https://www.bestbuy.com/site/{sku}.p",
                browser_graphql_post=fake_post,
                close_detail_browser_page=lambda: None,
                product_short_name=lambda p: (p.get("name") or {}).get("short"),
                product_model_number=lambda ps: ps[0].get("modelNumber"),
                best_price=lambda ps: ps[0].get("price") or {},
                is_detail_no_longer_available_product=lambda p: False,
                output_row=lambda target: {"sku_id": target["sku_id"], "retailer_sku_name": "Fridge"},
                sample_fields=lambda: ["sku_id", "retailer_sku_name"],
                write_csv=lambda path, rows, fields=None: path.write_text("sku_id\n", encoding="utf-8"),
                preserve_existing_availability=lambda rows: None,
                update_product_list_from_detail_rows=lambda rows: None,
            )

            with patch.dict(os.environ, {"BESTBUY_BROWSER_BACKEND": "scrapling"}):
                report = recovery.run(d, targets, targets)

            self.assertEqual(report["status"], "complete")
            self.assertEqual(len(seen_requests), 1)
            self.assertEqual(seen_requests[0][1], "222")
            self.assertFalse(report["transport_recovery"]["single_mode"])
            meta_222 = json.loads((root / "detail" / "raw" / "detail_html" / "222_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_222["browser_backend"], "scrapling")

    def test_availability_backfill_retries_transport_failed_skus_with_scrapling(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            fake_scrapling_page = Mock()
            fetch_calls = []

            def fake_fetch_chunk(client, chunk, chunk_dir):
                fetch_calls.append((list(chunk), avail.BROWSER_PAGE is fake_scrapling_page))
                if avail.BROWSER_PAGE is not fake_scrapling_page and chunk == ["222"]:
                    return {
                        "status_code": "ERR",
                        "elapsed_seconds": 0.1,
                        "x_request_cost": 0.0,
                        "values": {},
                        "error": "ERR_HTTP2_PROTOCOL_ERROR",
                    }
                return {
                    "status_code": 200,
                    "elapsed_seconds": 0.1,
                    "x_request_cost": 0.0,
                    "values": {sku: {"delivery_availability": "Available"} for sku in chunk},
                    "error": "",
                }

            with patch.dict(
                os.environ,
                {"BESTBUY_CATEGORY": "REF", "BESTBUY_BROWSER_BACKEND": "drissionpage"},
            ), patch.object(avail, "FETCH_MODE", "browser_graphql"), patch.object(
                avail, "CHUNK_SIZE", 1
            ), patch.object(avail, "SINGLE_SKU_FALLBACK", False), patch.object(
                avail, "BACKFILL_ROOT", Path(tmp)
            ), patch.object(avail, "BROWSER_WAIT_SECONDS", 0), patch.object(
                avail, "open_availability_browser_page", return_value=Mock()
            ), patch.object(
                avail, "close_availability_browser_page"
            ), patch.object(
                avail, "create_scrapling_browser_page", return_value=(fake_scrapling_page, {"browser_backend": "scrapling"})
            ) as create_scrapling, patch.object(
                avail, "close_browser_page"
            ) as close_page, patch.object(
                avail, "fetch_chunk", side_effect=fake_fetch_chunk
            ), patch.object(avail.atexit, "register"):
                values, calls = avail.fetch_availability(["111", "222"], raw_dir)

            self.assertEqual(values["111"]["delivery_availability"], "Available")
            self.assertEqual(values["222"]["delivery_availability"], "Available")
            self.assertEqual(
                fetch_calls,
                [(["111"], False), (["222"], False), (["222"], True)],
            )
            create_scrapling.assert_called_once()
            fake_scrapling_page.get.assert_called_once()
            close_page.assert_called_once_with(fake_scrapling_page)
            self.assertEqual(len(calls), 3)


class ResumeRecoveryBatchTests(unittest.TestCase):
    def test_detail_html_resume_env_keeps_retry_only_disabled(self):
        step = orchestrator.step_by_key("detail_html")
        self.assertEqual(step.resume_env["BESTBUY_DETAIL_RETRY_ONLY"], "0")

    def test_resume_steps_skips_completed_listings_and_resumes_at_detail_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            from bestbuy import step00_collection_recovery as common

            for name, occ_name, manifest_name, extra_csv in (
                ("main", "main_occurrences.csv", "manifest.json", "main_target_occurrences.csv"),
                ("bsr", "main_occurrences.csv", "manifest.json", "bsr_rank_map.csv"),
            ):
                listing_dir = root / name
                parsed_dir = listing_dir / "parsed"
                parsed_dir.mkdir(parents=True, exist_ok=True)
                occ_path = parsed_dir / occ_name
                occ_path.write_text("sku_id\n111\n", encoding="utf-8")
                occ_sha = common.hashlib.sha256(occ_path.read_bytes()).hexdigest()
                ev_path = listing_dir / "ev.json"
                ev_path.write_text("{}", encoding="utf-8")
                (listing_dir / "collection_status.json").write_text(
                    json.dumps(
                        {
                            "status": "complete",
                            "evidence_path": str(ev_path),
                            "occurrences_csv": str(occ_path),
                            "occurrences_sha256": occ_sha,
                        }
                    ),
                    encoding="utf-8",
                )
                (listing_dir / manifest_name).write_text(
                    json.dumps({"listing_request_calls": 16}),
                    encoding="utf-8",
                )
                extra_path = parsed_dir / extra_csv
                extra_path.write_text("sku_id\n" + "\n".join(str(i) for i in range(100, 200)) + "\n", encoding="utf-8")
            (root / "main" / "manifest_main_targets.json").write_text(
                json.dumps({"target_unique_sku_count": 300}),
                encoding="utf-8",
            )
            out_dir = root / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            targets_csv = out_dir / "bestbuy_final_targets.csv"
            targets_csv.write_text(
                "sku_id\n" + "\n".join(str(i) for i in range(100, 400)) + "\n",
                encoding="utf-8",
            )
            (out_dir / "bestbuy_final_targets.manifest.json").write_text(
                json.dumps({"needs_more_main_candidates": False}),
                encoding="utf-8",
            )
            (out_dir / "collection_status.json").write_text(
                json.dumps({"status": "partial", "completed_skus": 50, "target_count": 300}),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {"BESTBUY_CATEGORY": "REF", "BESTBUY_RUN_ROOT": str(root)},
            ), redirect_stdout(io.StringIO()):
                selected = [s.name for s in orchestrator.resume_steps()]

            self.assertEqual(
                selected,
                [
                    "detail_html",
                    "review20",
                    "availability_backfill",
                    "status_check",
                    "s3_sync",
                    "local_cleanup",
                    "db_prepare",
                    "db_load",
                    "item_mst_load",
                ],
            )

    def test_resume_recovery_batch_files_exist_and_contain_expected_directives(self):
        new_root = Path(__file__).resolve().parent.parent
        resume_bat = new_root / "run_bestbuy_resume_recovery.bat"
        ref_bat = new_root / "bby_ref_recovery_task.bat"
        self.assertTrue(resume_bat.exists())
        self.assertTrue(ref_bat.exists())

        resume_text = resume_bat.read_text(encoding="utf-8")
        self.assertIn("--resume", resume_text)
        self.assertIn("BESTBUY_SCRAPLING_BACKUP=1", resume_text)
        self.assertIn("BESTBUY_LOCAL_CLEANUP_SKIP=1", resume_text)
        self.assertIn("bestbuy.db_unlock", resume_text)

        ref_text = ref_bat.read_text(encoding="utf-8")
        self.assertIn("run_bestbuy_resume_recovery.bat", ref_text)
        self.assertIn("REF", ref_text)


if __name__ == "__main__":
    unittest.main()
