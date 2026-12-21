"""Redirect identity and storage checks using mocks, never a live DB."""
import unittest
from unittest.mock import MagicMock, Mock, patch

from amazon.tv.amazon_tv_dt import AmazonTVDetailCrawler
from amazon.tv.amazon_tv_dt_update import AmazonTVDetailUpdateCrawler


PARENT = 'B0HF1TLYJL'
CHILD = 'B0HF1XFJKR'
ORIGINAL_URL = f'https://www.amazon.com/dp/{PARENT}'
LANDING_URL = f'https://www.amazon.com/dp/{CHILD}?th=1'
TITLE = 'Samsung M70H Series 4K Vision AI Smart TV Bundle (50)'
HTML = f'<html><span id="productTitle">{TITLE}</span></html>'


def crawler_for(landing_url=LANDING_URL):
    crawler = AmazonTVDetailCrawler.__new__(AmazonTVDetailCrawler)
    crawler.account_name = 'Amazon'
    crawler.batch_id = 'offline-test'
    crawler.capture_base_dir = 'unused'
    crawler.test_mode = False  # DB object is always a mock.
    crawler.detail_report = {'redirects': []}
    crawler.page = Mock()
    crawler.page.url = 'https://www.amazon.com/'
    crawler.page.html = HTML
    crawler.page.get.side_effect = lambda url: setattr(crawler.page, 'url', landing_url)
    crawler.recover_amazon_pages = Mock(return_value=True)
    crawler.get_tv_specs_from_mst = Mock(side_effect=AssertionError('landing details must not be read'))
    crawler.extract_sku = Mock(side_effect=AssertionError('landing details must not be read'))
    crawler.ensure_db_connection = Mock(return_value=True)
    crawler.db_conn = MagicMock()
    return crawler


class RedirectIdentityTests(unittest.TestCase):
    def crawl(self, listing_title):
        crawler = crawler_for()
        product = {'item': PARENT, 'product_url': ORIGINAL_URL,
                   'retailer_sku_name': listing_title}
        with patch('amazon.tv.amazon_tv_dt.time.sleep'), patch('builtins.print'):
            result = crawler.crawl_detail(product)
        return crawler, result

    def test_real_asins_same_name_remain_original_and_skip_landing(self):
        crawler, result = self.crawl(TITLE)
        self.assertTrue(result['redirect'])
        self.assertEqual(result['_detail_skip'], 'asin_mismatch')
        self.assertEqual(result['_redirect_decision'], 'same_name_listing_only')
        self.assertEqual(result['item'], PARENT)
        self.assertEqual(result['product_url'], ORIGINAL_URL)
        self.assertEqual(result['landing_asin'], CHILD)
        self.assertNotIn('_redirect_use_landing', result)
        crawler.get_tv_specs_from_mst.assert_not_called()
        crawler.extract_sku.assert_not_called()

    def test_different_name_also_keeps_requested_identity(self):
        crawler, result = self.crawl('Different listing title')
        self.assertEqual((result['item'], result['product_url']), (PARENT, ORIGINAL_URL))
        self.assertEqual(result['_detail_skip'], 'asin_mismatch')
        self.assertEqual(result['_redirect_decision'], 'name_mismatch_listing_only')
        crawler.get_tv_specs_from_mst.assert_not_called()

    def test_matching_asin_continues_normally(self):
        crawler = crawler_for(ORIGINAL_URL)
        crawler.page.url = ORIGINAL_URL
        product = {'item': PARENT, 'product_url': ORIGINAL_URL, 'retailer_sku_name': TITLE}
        with patch('builtins.print'):
            crawler.resolve_loaded_product_url_for_tv(product, ORIGINAL_URL)
        self.assertFalse(product['redirect'])
        self.assertNotIn('_detail_skip', product)
        self.assertEqual(product['item'], PARENT)

    def test_fake_insert_contains_requested_item_and_url_not_landing_values(self):
        crawler, result = self.crawl(TITLE)
        with patch('builtins.print'):
            self.assertTrue(crawler.save_to_retail_com(result))
        sql, params = crawler.db_conn.cursor.return_value.execute.call_args.args
        fields = sql.split('(', 1)[1].split(')', 1)[0].split(', ')
        row = dict(zip(fields, params))
        self.assertEqual((row['item'], row['product_url'], row['redirect']),
                         (PARENT, ORIGINAL_URL, True))
        self.assertIsNone(row['screen_size'])
        self.assertIsNone(row['final_sku_price'])
        self.assertIsNone(row['star_rating'])

    def test_insert_rejects_existing_item_url_conflict_before_db_call(self):
        crawler = crawler_for()
        product = {'item': CHILD, 'product_url': ORIGINAL_URL}
        with patch('builtins.print'):
            self.assertFalse(crawler.save_to_retail_com(product))
        crawler.db_conn.cursor.assert_not_called()

    def test_insert_rejects_item_when_url_asin_cannot_be_verified(self):
        crawler = crawler_for()
        with patch('builtins.print'):
            self.assertFalse(crawler.save_to_retail_com(
                {'item': PARENT, 'product_url': 'https://www.amazon.com/unidentifiable'}))
        crawler.db_conn.cursor.assert_not_called()

    def test_update_skips_redirect_without_upsert_or_update(self):
        updater = AmazonTVDetailUpdateCrawler.__new__(AmazonTVDetailUpdateCrawler)
        updater.save_to_retail_com = Mock()
        updater.upsert_item_mst = Mock()
        with patch('builtins.print'):
            result = updater._save_crawled_update({'_detail_skip': 'asin_mismatch'}, {})
        self.assertEqual(result, 'skipped')
        updater.save_to_retail_com.assert_not_called()
        updater.upsert_item_mst.assert_not_called()

    def test_update_rejects_item_url_conflict_before_db_call(self):
        updater = AmazonTVDetailUpdateCrawler.__new__(AmazonTVDetailUpdateCrawler)
        updater.mode = updater.MODE_ITEM_NULL
        updater.test_mode = False
        updater.db_conn = MagicMock()
        with patch('builtins.print'):
            self.assertFalse(updater.save_to_retail_com(
                {'id': 123, 'item': CHILD, 'product_url': ORIGINAL_URL}))
        updater.db_conn.cursor.assert_not_called()


if __name__ == '__main__':
    unittest.main()
