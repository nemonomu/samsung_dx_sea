"""Offline tests using the actual listing writers and a temporary SQLite database."""
import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from walmart.tv import lab_batch, listing_quota, wmart_tv_crawl as production
from walmart.tv.wmart_tv_replay_saves import replay_batch
from walmart.tv.wmart_tv_dt_update import WalmartTVDetailUpdateCrawler


class Cursor(sqlite3.Cursor):
    def execute(self, query, params=()):
        return super().execute(query.replace('%s', '?'), params)

    def executemany(self, query, params):
        return super().executemany(query.replace('%s', '?'), params)


class Connection(sqlite3.Connection):
    closed = False

    def cursor(self):
        return super().cursor(Cursor)

    def close(self):
        self.closed = True
        super().close()


class ListingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'test.db'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TABLE wmart_tv_product_list (
            id INTEGER PRIMARY KEY, account_name, page_type, retailer_sku_name, offer,
            final_sku_price, original_sku_price, pick_up_availability, fastest_delivery,
            delivery_availability, sku_status, available_quantity_for_purchase, inventory_status,
            main_rank, main_page_number, bsr_rank, bsr_page_number, product_url,
            calendar_week, crawl_datetime, batch_id)''')

        def connect(crawler):
            crawler.db_conn = sqlite3.connect(self.path, factory=Connection)
            self.addCleanup(crawler.db_conn.close)
            return True

        def initialize(crawler):
            connect(crawler)
            crawler.next_data_client.renderer = object()
            crawler.next_data_client.last_result = {}
            if crawler.page_type == 'bsr':
                crawler.db_item_map = crawler.build_db_item_cache('wmart_tv_product_list')
            return True

        self.enterContext(patch.object(production.BaseCrawler, 'connect_db', connect))
        self.enterContext(patch.object(production.BaseCrawler, 'is_product_excluded', return_value=False))
        self.enterContext(patch('time.sleep'))
        self.enterContext(patch.object(production, 'tv_collection_receipt'))
        self.enterContext(patch.object(production, 'send_walmart_tv_email_report'))
        self.enterContext(patch('walmart.tv.walmart_tv_telegram.send'))
        self.enterContext(patch.object(production, 'WalmartTVBrowserRenderer'))
        self.sizes = {'main': 29, 'bsr': 9}
        self.pages = {'main': [], 'bsr': []}
        self.end = {}

        def fetch(crawler, page, **kwargs):
            kind = crawler.page_type
            self.pages[kind].append(page)
            if page > self.end.get(kind, 12):
                return []
            width = self.sizes[kind]
            start = (page - 1) * width + (251 if kind == 'bsr' else 1)
            rows = []
            for item in range(start, start + width):
                rows.append(dict(account_name='Walmart', page_type=kind, retailer_sku_name='TV',
                                 offer=None, pick_up_availability=None, fastest_delivery=None,
                                 delivery_availability=None, sku_status=None, inventory_status=None,
                                 available_quantity_for_purchase=None, page_number=page,
                                 product_url=f'https://www.walmart.com/ip/{item}',
                                 calendar_week='w51', crawl_datetime='2026-12-20', batch_id='w_test'))
            return rows + [rows[0], dict(rows[0], retailer_sku_name='Used TV',
                                        product_url=f'https://www.walmart.com/ip/900{page}')]

        for cls in (production.WalmartTVMainCrawler, production.WalmartTVBSRCrawler):
            self.enterContext(patch.object(cls, 'initialize', initialize))
            self.enterContext(patch.object(cls, 'crawl_page', fetch))
            self.enterContext(patch.object(cls, 'crawl_page_direct', fetch))
        self.detail = self.enterContext(patch.object(production, 'WalmartTVDetailCrawler'))
        self.detail.return_value.run.return_value = True
        self.detail.return_value.detail_report = {'target_records': 350, 'saved_records': 350}

    def integrated(self, batch=None, resume=None):
        runner = production.WalmartTVIntegratedCrawler(batch_id=batch, resume_from=resume)
        runner.base_crawler = MagicMock()
        runner.base_crawler.generate_batch_id.return_value = 'w_test'
        return runner

    def lab(self, previous=None, zenrows=False):
        runner = self.integrated('w_test')
        runner._lab_previous_status = previous
        runner._lab_output_directory = self.root
        runner._lab_transport = MagicMock(route='test')
        runner._lab_zenrows_only = zenrows
        return runner

    def counts(self):
        return self.db.execute('SELECT count(main_rank), count(bsr_rank), count(*) '
                               'FROM wmart_tv_product_list').fetchone()

    def test_both_continue_after_ten_and_cap_last_page(self):
        self.assertTrue(self.integrated().run())
        self.assertEqual(self.pages['main'], list(range(1, 12)))
        self.assertEqual(self.pages['bsr'], list(range(1, 13)))
        self.assertEqual(self.counts(), (300, 100, 350))
        self.detail.return_value.run.assert_called_once()
        self.assertTrue(self.integrated('w_test', 'main').run())
        self.assertEqual(self.counts(), (300, 100, 350))
        self.assertEqual(self.detail.return_value.run.call_count, 2)

    def test_main_short_blocks_every_resume_and_replay(self):
        self.end['main'] = 10
        self.assertFalse(self.integrated().run())
        self.assertEqual(self.counts(), (290, 100, 350))
        calls = {kind: list(pages) for kind, pages in self.pages.items()}
        for stage in (None, 'main', 'bsr', 'detail'):
            self.assertFalse(self.integrated('w_test', stage).run())
        self.assertFalse(replay_batch('w_test', directory=self.root))
        self.assertFalse(WalmartTVDetailUpdateCrawler(batch_id='w_test', test_mode=False).initialize())
        self.assertEqual(self.pages, calls)
        self.detail.assert_not_called()

    def test_bsr_short_and_duplicate_ranks_block(self):
        self.end['bsr'] = 11
        self.assertFalse(self.integrated().run())
        self.assertEqual(self.counts(), (300, 99, 349))
        self.db.execute('UPDATE wmart_tv_product_list SET bsr_rank=99 WHERE main_rank=1')
        self.db.commit()
        self.assertEqual(self.counts()[:2], (300, 100))
        self.assertFalse(self.integrated('w_test', 'detail').run())
        self.detail.assert_not_called()

    def test_cycle_stops_without_a_page_limit(self):
        crawler = production.WalmartTVMainCrawler(test_mode=False, batch_id='w_test')
        fetch = crawler.crawl_page
        crawler.crawl_page = lambda page: fetch(1 if page == 3 else page)
        self.assertFalse(crawler.run())
        self.assertEqual(self.pages['main'], [1, 2, 1])
        self.assertEqual(self.counts(), (58, 0, 58))

    def test_real_last_page_is_not_quota_completion(self):
        data = {'props': {'pageProps': {'initialData': {
            'searchResult': {'paginationV2': {'maxPage': '10'}}}}}}
        crawler = production.WalmartTVMainCrawler(test_mode=False, batch_id='w_test')
        fetch = crawler.crawl_page

        def with_pagination(page):
            crawler._last_page = listing_quota.last_page(data)
            return fetch(page)

        crawler.crawl_page = with_pagination
        self.assertFalse(crawler.run())
        self.assertEqual(self.pages['main'], list(range(1, 11)))
        self.assertEqual(self.counts(), (290, 0, 290))

    def test_over_quota_and_duplicate_products_are_rejected(self):
        self.assertTrue(self.integrated().run())
        self.db.execute("UPDATE wmart_tv_product_list SET main_rank=301 WHERE bsr_rank=100")
        self.db.commit()
        self.assertFalse(self.integrated('w_test', 'detail').run())
        self.db.execute("UPDATE wmart_tv_product_list SET main_rank=NULL, "
                        "product_url='https://www.walmart.com/ip/tv/251' WHERE bsr_rank=100")
        self.db.commit()
        self.assertFalse(self.integrated('w_test', 'bsr').run())
        self.detail.return_value.run.assert_called_once()

    def test_bat_blocks_incomplete_lists_before_details_or_replay(self):
        self.end['bsr'] = 9
        with patch.object(lab_batch, 'WalmartTVDetailCrawler') as details, \
                patch('walmart.tv.wmart_tv_replay_saves.replay_batch') as replay:
            runner = self.lab()
            self.assertFalse(lab_batch.run_lab_batch(runner))
            self.assertEqual(self.counts(), (300, 81, 331))
            self.assertEqual(runner._telegram_status['state'], 'partial')
            (self.root / 'save_recovery').mkdir()
            (self.root / 'save_recovery' / 'test.pending.json').write_text('{}')
            self.end.clear()
            for zenrows in (False, True):
                self.assertFalse(lab_batch.run_lab_batch(self.lab(runner._telegram_status, zenrows)))
            self.assertEqual(self.counts(), (300, 81, 331))
            self.assertEqual(self.pages['bsr'], list(range(1, 11)))
            details.assert_not_called()
            replay.assert_not_called()

    def test_bat_complete_lists_allow_details(self):
        with patch.object(lab_batch, 'WalmartTVDetailCrawler', self.detail), \
                patch.object(lab_batch, 'pending_details', side_effect=[350, 0]):
            self.assertTrue(lab_batch.run_lab_batch(self.lab()))
        self.assertEqual(self.counts(), (300, 100, 350))
        self.detail.return_value.run.assert_called_once()

    def test_bat_resume_only_reads_complete_listings(self):
        self.assertTrue(self.integrated().run())
        self.db.execute('CREATE TABLE tv_retail_com (account_name, batch_id, product_url)')
        calls = {kind: list(pages) for kind, pages in self.pages.items()}
        with patch.object(lab_batch, 'WalmartTVDetailCrawler', self.detail), \
                patch.object(lab_batch, 'pending_details', side_effect=[350, 0]), \
                patch('walmart.tv.lab_saved_full.recover_saved_full', return_value=[]), \
                patch('walmart.tv.lab_saved_partial.recover_saved_partials', return_value=[]):
            self.assertTrue(lab_batch.run_lab_batch(self.lab({'batch_id': 'w_test'})))
        self.assertEqual(self.pages, calls)
        self.assertEqual(self.counts(), (300, 100, 350))
        self.assertEqual(self.detail.return_value.run.call_count, 2)

    def test_database_error_is_not_permission_to_resume(self):
        connection = MagicMock()
        connection.cursor.side_effect = RuntimeError()
        self.assertFalse(listing_quota.check_listings('w_test', connection).valid)


if __name__ == '__main__':
    unittest.main()
