import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.lab_full_miss import FullMissQueue


class DetailPassTests(unittest.TestCase):
    def test_real_detail_run_defers_failed_fields_until_all_primary_items_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = WalmartTVDetailCrawler(batch_id='lab_batch')
            crawler._lab_transport = Mock()
            crawler.save_recovery_dir = Path(tmp)
            crawler.initialize = Mock(return_value=True)
            products = [{'product_url': f'https://www.walmart.com/ip/{i}', 'page_type': 'main'} for i in (1, 2)]
            crawler.load_product_list = Mock(return_value=products)
            timeline = []

            def initial(chunk, on_result, on_miss=None):
                for index, product in chunk:
                    timeline.append('primary' + str(index))
                    row = {'item': str(index), 'product_url': product['product_url'],
                           'final_sku_price': '$10.00', '_detail_source': 'scrapling',
                           '_lab_failed_urls': ([f'https://www.walmart.com/reviews/product/{index}?page=1']
                                                if index == 1 else []), '_lab_similar_deferred': False}
                    on_result(index, product, row)
                return {}, {}, {}

            crawler._collect_detail_initial_parallel = initial
            crawler.save_detail_result = Mock(side_effect=lambda row: timeline.append('save' + row['item']) or True)

            def recover(owner, product, row, transport):
                timeline.append('backup' + row['item'])
                return dict(row, _lab_failed_urls=[]), [{'stage': 'review', 'status': 'recovered'}]

            with patch('walmart.tv.lab_partial_recovery.recover_partial', side_effect=recover):
                self.assertTrue(crawler.run())
            self.assertEqual(timeline, ['primary1', 'primary2', 'save2', 'backup1', 'save1'])
            self.assertEqual(crawler.detail_report['saved_records'], 2)
            self.assertEqual(len(list(Path(tmp).rglob('*.pending.json'))), 0)
            self.assertEqual(len(list(Path(tmp).rglob('*.saved.json'))), 2)

    def test_resume_preserves_full_failure_and_does_not_repeat_primary(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = WalmartTVDetailCrawler(batch_id='lab_batch')
            crawler._lab_transport = Mock()
            crawler.save_recovery_dir = Path(tmp)
            crawler.initialize = Mock(return_value=True)
            products = [{'product_url': f'https://www.walmart.com/ip/{i}', 'page_type': 'main'} for i in (1, 2)]
            crawler.load_product_list = Mock(return_value=products)
            crawler.load_mst_specs_cache = Mock(return_value={})
            queue = FullMissQueue(Path(tmp) / 'lab_full_misses', 'lab_batch')
            queue.add(products[0], 'no_next_data', [{'stage': 'detail_next_data_no_next_data'}])
            timeline = []

            def initial(chunk, on_result, on_miss=None):
                self.assertEqual([index for index, _ in chunk], [2])
                timeline.append('primary2')
                on_result(2, products[1], {'item': '2', 'product_url': products[1]['product_url'],
                                            '_detail_source': 'scrapling'})
                return {}, {}, {}

            def recovery(misses, specs, on_result):
                self.assertEqual(set(misses), {1})
                timeline.append('backup1')
                recovered = {'item': '1', 'product_url': products[0]['product_url'], '_detail_source': 'zenrows_static'}
                on_result(1, products[0], recovered)
                return {1: recovered}, {}

            crawler._collect_detail_initial_parallel = initial
            crawler.collect_detail_zenrows_recovery_parallel = recovery
            crawler.save_detail_result = Mock(side_effect=lambda row: timeline.append('save' + row['item']) or True)
            self.assertTrue(crawler.run())
            self.assertEqual(timeline, ['primary2', 'save2', 'backup1', 'save1'])
            self.assertIsNone(queue.read(products[0]))

    def test_partial_backup_keeps_failed_review_in_durable_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = WalmartTVDetailCrawler(batch_id='lab_batch')
            crawler._lab_transport = Mock()
            crawler.save_recovery_dir = Path(tmp)
            crawler.initialize = Mock(return_value=True)
            product = {'product_url': 'https://www.walmart.com/ip/1', 'page_type': 'main'}
            crawler.load_product_list = Mock(return_value=[product])

            def initial(chunk, on_result, on_miss=None):
                entry = {'product': product, 'reason': 'no_next_data', 'diagnostics': [], 'error': None}
                on_miss(1, product, entry)
                return {}, {1: entry}, {}

            def recovery(misses, specs, on_result):
                row = {'item': '1', 'product_url': product['product_url'], '_detail_source': 'zenrows_static',
                       '_lab_failed_urls': ['https://www.walmart.com/reviews/product/1?page=2'],
                       '_lab_similar_deferred': False}
                on_result(1, product, row)
                return {1: row}, {}

            crawler._collect_detail_initial_parallel = initial
            crawler.collect_detail_zenrows_recovery_parallel = recovery
            crawler.save_detail_result = Mock(return_value=True)
            self.assertFalse(crawler.run())
            full = FullMissQueue(Path(tmp) / 'lab_full_misses', 'lab_batch')
            self.assertIsNone(full.read(product))
            from walmart.tv.lab_partial_recovery import PartialQueue
            partial = PartialQueue(Path(tmp) / 'lab_partials', 'lab_batch').read(product)
            self.assertEqual(partial['_lab_failed_urls'], ['https://www.walmart.com/reviews/product/1?page=2'])


if __name__ == '__main__':
    unittest.main()
