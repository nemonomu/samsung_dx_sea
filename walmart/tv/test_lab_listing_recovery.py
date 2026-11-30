import tempfile
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import Mock

from walmart.tv.lab_listing import ListingPass
from unittest.mock import patch

try:
    import config
    _stub_config = False
except ModuleNotFoundError as exc:
    if exc.name != 'config':
        raise
    sys.modules['config'] = types.SimpleNamespace(DB_CONFIG={})
    _stub_config = True
try:
    from walmart.tv.wmart_tv_main import WalmartTVMainCrawler
    from walmart.tv.wmart_tv_bsr import WalmartTVBSRCrawler
finally:
    if _stub_config:
        del sys.modules['config']


def row(item):
    return {'product_url': 'https://www.walmart.com/ip/' + str(item), 'retailer_sku_name': 'TV'}


def make_crawler():
    crawler = Mock()
    crawler.batch_id = 'b1'
    crawler.account_name = 'Walmart'
    crawler.page_type = 'main'
    crawler.test_mode = False
    crawler.max_products = 3
    crawler.max_pages = 3
    crawler.current_rank = 0
    crawler.saved_items = set()
    crawler.stats = {'saved': 0}
    crawler.preowned_keywords = []
    crawler.extract_item.side_effect = lambda url: url.rsplit('/', 1)[-1]
    crawler.find_excluded_keyword.return_value = None
    crawler.is_product_excluded.return_value = False
    def save(records):
        crawler.current_rank += len(records)
        crawler.saved_items.update(crawler.extract_item(record['product_url']) for record in records)
        return len(records)
    crawler.save_products.side_effect = save
    return crawler


class ListingPassTests(unittest.TestCase):
    def test_bsr_update_insert_and_restart_after_commit_before_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / 'state.json'
            crawler = WalmartTVBSRCrawler(test_mode=False, batch_id='b1')
            crawler.db_conn = Mock()
            crawler.max_products = 2
            crawler.db_item_map = {'1': 100}
            crawler.is_product_excluded = Mock(return_value=False)
            def full_row(item):
                value = {key: None for key in ('offer', 'pick_up_availability', 'fastest_delivery',
                         'delivery_availability', 'sku_status', 'available_quantity_for_purchase',
                         'inventory_status', 'calendar_week', 'crawl_datetime')}
                value.update(row(item), account_name='Walmart', page_type='bsr', page_number=1, batch_id='b1')
                return value
            listing = ListingPass(crawler, state_path)
            listing.pages = {1: {'status': 'ok', 'records': [full_row(1), full_row(2)]}}
            listing.persist()  # crash window: page saved in state, DB commit follows, applied checkpoint not updated
            self.assertEqual(crawler.save_products(listing.pages[1]['records']), {'insert': 1, 'update': 1})
            cursor = crawler.db_conn.cursor.return_value
            writes = cursor.executemany.call_args_list
            self.assertEqual(writes[0].args[1], [(1, 1, 100)])
            self.assertEqual(writes[1].args[1][0][12:15], (2, 1, row(2)['product_url']))
            crawler.db_conn.commit.assert_called_once()
            resumed = WalmartTVBSRCrawler(test_mode=False, batch_id='b1')
            resumed.max_products = 2
            resumed.db_conn = Mock()
            resumed.db_conn.cursor.return_value.fetchall.return_value = [
                (row(1)['product_url'], 1, 1), (row(2)['product_url'], 2, 1),
                (row(3)['product_url'], 0, None)]
            resumed.save_products = Mock(side_effect=AssertionError('already committed page rewritten'))
            restored = ListingPass(resumed, state_path)
            restored.apply_contiguous()
            self.assertEqual(restored.applied, {1})
            self.assertEqual(restored.saved_total, 2)
            self.assertEqual(resumed.current_rank, 2)
            self.assertEqual(resumed.saved_items, {'1', '2'})
            resumed.save_products.assert_not_called()

    def test_experiment_bsr_first_page_preserves_page_and_sort_query(self):
        crawler = WalmartTVBSRCrawler(test_mode=False, batch_id='b1')
        crawler._lab_transport = Mock()
        crawler.url_template = 'https://www.walmart.com/search?q=tv&sort=best_seller&page={page}'
        crawler.next_data_client = Mock()
        crawler.next_data_client.fetch_next_data.return_value = {'next_data': {'query': {'page': '1'}},
                                                                  'source': 'scrapling'}
        with patch('walmart.tv.wmart_tv_bsr.parse_listing_products', return_value=[row(1)]):
            self.assertEqual(crawler.crawl_page_direct(1), [row(1)])
        self.assertEqual(crawler.next_data_client.fetch_next_data.call_args.args[0],
                         'https://www.walmart.com/search?q=tv&sort=best_seller&page=1')

    def test_actual_main_writer_receives_recovered_rows_in_rank_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = WalmartTVMainCrawler(test_mode=False, batch_id='b1')
            crawler.db_conn = Mock()
            crawler.max_products = 2
            crawler.is_product_excluded = Mock(return_value=False)
            listing = ListingPass(crawler, Path(tmp) / 'state.json')
            def full_row(item, page):
                value = {key: None for key in ('offer', 'pick_up_availability', 'fastest_delivery',
                         'delivery_availability', 'sku_status', 'available_quantity_for_purchase',
                         'inventory_status', 'calendar_week', 'crawl_datetime')}
                value.update(row(item), account_name='Walmart', page_type='main', page_number=page, batch_id='b1')
                return value
            listing.pages = {1: {'status': 'failed', 'records': []},
                             2: {'status': 'ok', 'records': [full_row(2, 2)], 'zip': '12345'}}
            listing.fetch = Mock(side_effect=lambda page, phase: {'status': 'ok',
                'records': [full_row(page, page)], 'zip': '12345', 'source': 'zenrows_static'})
            listing.apply_contiguous()
            crawler.db_conn.commit.assert_not_called()
            listing.recover_missing()
            listing.apply_contiguous()
            inserts = crawler.db_conn.cursor.return_value.executemany.call_args_list
            self.assertEqual([call.args[1][0][12] for call in inserts], [1, 2])
            self.assertEqual([call.args[1][0][14] for call in inserts],
                             [row(1)['product_url'], row(2)['product_url']])
            self.assertEqual(crawler.db_conn.commit.call_count, 2)

    def test_first_page_failure_recovers_after_primary_and_keeps_writer_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = make_crawler()
            listing = ListingPass(crawler, Path(tmp) / 'state.json')
            calls = []
            def fetch(page, phase):
                calls.append((phase, page))
                if phase == 'primary' and page == 1:
                    return {'status': 'failed', 'records': []}
                return {'status': 'ok', 'records': [row(page)], 'zip': '12345',
                        'source': 'zenrows_static' if phase == 'backup' else 'scrapling'}
            listing.fetch = fetch
            listing.collect_primary()
            listing.apply_contiguous()
            crawler.save_products.assert_not_called()
            listing.recover_missing()
            listing.apply_contiguous()
            self.assertEqual(calls[:3], [('primary', 1), ('primary', 2), ('primary', 3)])
            self.assertEqual(calls[3:], [('backup', 1), ('backup', 2)])
            self.assertEqual([call.args[0][0]['product_url'] for call in crawler.save_products.call_args_list],
                             [row(1)['product_url'], row(2)['product_url'], row(3)['product_url']])
            self.assertEqual(crawler.current_rank, 3)

    def test_mismatched_neighbor_keeps_failure_and_does_not_write_later_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = make_crawler()
            listing = ListingPass(crawler, Path(tmp) / 'state.json')
            listing.pages = {1: {'status': 'failed', 'records': []},
                             2: {'status': 'ok', 'records': [row(2)], 'zip': '12345'}}
            listing.fetch = Mock(side_effect=lambda page, phase: {
                'status': 'ok', 'records': [row(1 if page == 1 else 99)],
                'zip': '12345', 'source': 'zenrows_static'})
            listing.recover_missing()
            listing.apply_contiguous()
            self.assertEqual(listing.pages[1]['status'], 'failed')
            self.assertEqual(listing.pages[1]['recovery_failures'][-1]['reason'], 'boundary_order_or_route_mismatch')
            crawler.save_products.assert_not_called()

    def test_resume_uses_committed_rank_and_skips_previous_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / 'state.json'
            crawler = make_crawler()
            listing = ListingPass(crawler, state_path)
            listing.pages = {1: {'status': 'ok', 'records': [row(1)]},
                             2: {'status': 'failed', 'records': []},
                             3: {'status': 'ok', 'records': [row(3)]}}
            listing.apply_contiguous()
            resumed = make_crawler()
            cursor = Mock()
            cursor.fetchall.return_value = [(row(1)['product_url'], 1, 1)]
            resumed.db_conn.cursor.return_value = cursor
            restored = ListingPass(resumed, state_path)
            self.assertEqual(restored.applied, {1})
            self.assertEqual(restored.crawler.current_rank, 1)
            restored.apply_contiguous()
            resumed.save_products.assert_not_called()
            self.assertEqual(restored.pages[3]['records'], [row(3)])

    def test_missing_page_in_checkpoint_does_not_assign_later_rank(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = make_crawler()
            listing = ListingPass(crawler, Path(tmp) / 'state.json')
            listing.pages = {2: {'status': 'ok', 'records': [row(2)]}}
            listing.apply_contiguous()
            crawler.save_products.assert_not_called()
            self.assertEqual(listing.events[-1]['status'], 'rank_gap_unresolved')

    def test_failed_writer_restores_rank_and_deduplication_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = make_crawler()
            listing = ListingPass(crawler, Path(tmp) / 'state.json')
            listing.pages = {1: {'status': 'ok', 'records': [row(1)]}}
            def fail(records):
                crawler.current_rank = 1
                crawler.saved_items.add('1')
                raise ValueError('failed')
            crawler.save_products.side_effect = fail
            with self.assertRaises(ValueError):
                listing.apply_contiguous()
            self.assertEqual(crawler.current_rank, 0)
            self.assertEqual(crawler.saved_items, set())
            self.assertFalse(listing.applied)

if __name__ == '__main__':
    unittest.main()
