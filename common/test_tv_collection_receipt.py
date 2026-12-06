from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from common.tv_collection_receipt import CollectionReceipt, atomic_collection_receipt


class CollectionReceiptTests(TestCase):
    def test_atomic_output_uses_original_date_and_verifies_all_db_counts(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        rows = [{"batch_id": "b_20261204", "account_name": "Bestbuy", "main_rank": "1", "bsr_rank": "",
                 "crawl_strdatetime": "2026-12-03T22:00:00-05:00"}]
        with TemporaryDirectory() as root, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': root}):
            for observed, expected in [([('2026-12-03', 1, 1, 0)], 'committed'),
                                       ([('2026-12-03', 1, 1, 1)], 'unconfirmed'),
                                       ([], 'unconfirmed')]:
                cursor.fetchall.return_value = observed
                with atomic_collection_receipt("Bestbuy", "REF", "ref_retail_com",
                                               rows, lambda: connection) as receipt:
                    self.assertEqual(Path(root) / '2026-12-03' / 'SEA-REF-bestbuy.attempts', receipt.file.parent)
                    self.assertEqual('running', json.loads(receipt.file.read_text())['state'])
                self.assertEqual(expected, json.loads(receipt.file.read_text())['state'])

    def test_atomic_rollback_and_nonproduction_output_do_not_publish_counts(self):
        connect = MagicMock()
        row = {"batch_id": "l_test", "account_name": "Lowes", "main_rank": "1",
               "crawl_datetime": "2026-12-04 08:00:00"}
        with TemporaryDirectory() as root, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': root}):
            with atomic_collection_receipt("Lowes", "LDY_DRYER", "test_ldy_dryer_retail",
                                           [row], connect) as excluded:
                self.assertIsNone(excluded)
            with self.assertRaises(RuntimeError):
                with atomic_collection_receipt("Lowes", "LDY_DRYER", "public.ldy_dryer_retail",
                                               [row], connect) as receipt:
                    raise RuntimeError("transaction rolled back")
            final = json.loads(receipt.file.read_text())
            self.assertEqual('unconfirmed', final['state'])
            self.assertNotIn('count', final)
        connect.assert_not_called()

    def test_bestbuy_full_load_requires_each_stage_to_finish(self):
        from bestbuy.new.bestbuy import step14_db_load as loader

        connect = MagicMock()
        row = {"batch_id": "b_test", "account_name": "Bestbuy",
               "crawl_datetime": "2026-12-04 08:00:00", "main_rank": "1"}
        with TemporaryDirectory() as root, patch.dict('os.environ', {
            'DX_DDAY_RECEIPTS_DIR': root, 'BESTBUY_FULL_COLLECTION_RECEIPT': '1', 'BESTBUY_BATCH_ID': 'b_test',
            'BESTBUY_DETAIL_LIMIT': '0', 'BESTBUY_DETAIL_SKUS': '', 'BESTBUY_AVAILABILITY_BACKFILL_LIMIT': '0',
        }), patch.object(loader, 'CATEGORY', 'TV'), patch.object(loader, 'read_csv', return_value=[row]), \
                patch('bestbuy.new.bestbuy.step00_collection_recovery.read_json') as read:
            read.side_effect = [{"status": "complete"}, {"status": "complete"}, {"status": "complete_with_warnings"}]
            with loader.full_collection_receipt('tv_retail_com', connect) as partial:
                self.assertIsNone(partial)
            read.side_effect = [{"status": "complete"}] * 3
            receipt = loader.full_collection_receipt('tv_retail_com', connect)
            try:
                self.assertEqual('running', json.loads(receipt.file.read_text())['state'])
            finally:
                receipt.close()
        connect.assert_not_called()


    def test_lowes_full_load_rejects_failed_listing_even_if_detail_matches(self):
        from lowes import step10_status_check, step14_db_load as loader

        connect = MagicMock()
        cursor = connect.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('2026-12-04', 1, 1, 0)]
        rows = [{"batch_id": "l_test", "account_name": "Lowes",
                 "crawl_strdatetime": "2026-12-04 07:00:00", "main_rank": 1}]
        with TemporaryDirectory() as root, patch.dict('os.environ', {
            'DX_DDAY_RECEIPTS_DIR': root, 'LOWES_FULL_COLLECTION_RECEIPT': '1', 'LOWES_MAIN_TARGET_LIMIT': '300',
        }, clear=True):
            root = Path(root)
            status_path = root / 'status.json'
            status_path.write_text(json.dumps(dict(final_target_rows=1, final_output_rows=1,
                                                   main_rows=1, bsr_rows=1, bsr_rank_rows=1)))
            for path, data in [
                ('main/manifest.json', dict(run_type='step01_main_list_uc_api',
                                            page_numbers=list(range(1, 15)), failed_pages=0)),
                ('detail/manifest_uc_xhr.json', dict(limit=0, failure=0, warning_sku_count=0,
                                                     product_type='REF', targets=1, success=1, output_rows=1)),
            ]:
                file = root / path
                file.parent.mkdir()
                file.write_text(json.dumps(data))
            bsr = root / 'bsr/manifest.json'
            bsr.parent.mkdir()
            with patch.object(loader, 'RUN_ROOT', root), patch.object(loader, 'PRODUCT_TYPE', 'REF'), \
                    patch.object(loader, 'TARGET_SCHEMA', 'public'), patch.object(loader, 'TARGET_TABLE', 'ref_retail_com'), \
                    patch.object(step10_status_check, 'LATEST_STATUS_JSON', status_path):
                for failed in ([48], []):
                    bsr.write_text(json.dumps(dict(run_type='step03_bsr_list', target_unique_rows=100,
                                                   failed_offsets=failed)))
                    with loader.full_collection_receipt(rows, connect) as receipt:
                        self.assertEqual(bool(failed), receipt is None)
                self.assertEqual('committed', json.loads(receipt.file.read_text())['state'])

    def test_running_and_committed_are_written_separately_per_attempt(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.side_effect = [[], [('2026-12-04', 127, 124, 91)]]
        cursor.fetchone.return_value = ('2026-12-04',)
        with TemporaryDirectory() as root, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': root}):
            receipt = CollectionReceipt('Amazon', 'a_test', lambda: connection)
            try:
                self.assertEqual(Path(root) / '2026-12-04' / 'SEA-TV-amazon.attempts', receipt.file.parent)
                running = json.loads(receipt.file.read_text())
                self.assertEqual('running', running['state'])
                self.assertGreater(datetime.fromisoformat(running['expires_at']),
                                   datetime.fromisoformat(running['started_at']))
            finally:
                receipt.close(complete=True)
            final = json.loads(receipt.file.read_text())
            self.assertEqual(('committed', 'a_test', 127, 124, 91),
                             tuple(final[key] for key in ('state', 'batch_id', 'count', 'main_count', 'bsr_count')))
        connection.set_session.assert_called_with(readonly=True)

    def test_partial_exit_cannot_publish_a_terminal_count(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('2026-12-04', 11, 11, 0)]
        with TemporaryDirectory() as root, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': root}):
            receipt = CollectionReceipt('Walmart', 'w_test', lambda: connection, resumed=True)
            receipt.close()
            final = json.loads(receipt.file.read_text())
            self.assertEqual('unconfirmed', final['state'])
            self.assertNotIn('count', final)
        self.assertEqual(1, connection.set_session.call_count)
