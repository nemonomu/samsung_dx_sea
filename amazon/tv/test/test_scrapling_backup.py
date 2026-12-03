import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from amazon.tv.scrapling_worker import classify
from amazon.tv.scrapling_backup import recover_detail
from amazon.tv.amazon_tv_dt import AmazonTVDetailCrawler
from amazon.tv.continue_shopping import ContinueShoppingBlocked


URL = 'https://www.amazon.com/dp/B012345678'
HTML = '<html><input id="ASIN" value="B012345678"><span id="productTitle">TV</span></html>'


class ScraplingBackupTests(unittest.TestCase):
    def response(self, body=HTML, status=200, url=URL):
        return SimpleNamespace(body=body.encode(), status=status, url=url)

    def test_identity_and_restrictions(self):
        self.assertEqual(classify(self.response(), 'B012345678')['status'], 'valid')
        self.assertEqual(classify(self.response(status=403), 'B012345678')['status'], 'restricted')
        self.assertEqual(classify(self.response(body='<title>Robot Check</title>'), 'B012345678')['status'], 'restricted')
        self.assertEqual(classify(self.response(url='https://www.amazon.com/dp/B087654321'), 'B012345678')['status'], 'identity_mismatch')
        self.assertEqual(classify(self.response(body='<span id="productTitle">TV</span>'), 'B012345678')['status'], 'identity_unverified')

    def test_only_missing_values_are_filled(self):
        crawler = Mock()
        crawler.page.cookies.return_value = [{'name': 'session-id', 'value': 'test'}]
        crawler.extract_final_sku_price.return_value = '$100'
        crawler.extract_original_sku_price.return_value = '$120'
        crawler.extract_star_rating.return_value = None
        crawler.extract_count_of_star_rating.return_value = None
        crawler.normalize_sku_popularity.return_value = None
        crawler.safe_extract_chain.return_value = None
        crawler.extract_model_year.return_value = None
        crawler.extract_delivery_field.return_value = None
        crawler.normalize_available_quantity_for_purchase.return_value = None
        output = 'AMAZON_SCRAPLING_RESULT=' + json.dumps({'status': 'valid', 'html': HTML})
        with patch.dict(os.environ, {'AMAZON_SCRAPLING_BACKUP': '1'}), patch('amazon.tv.scrapling_backup.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=output)):
            data, status = recover_detail(crawler, {'product_url': URL, 'final_sku_price': '$99'})
        self.assertEqual(data['final_sku_price'], '$99')
        self.assertEqual(data['original_sku_price'], '$120')
        self.assertTrue(status.startswith('partial:'))

    def test_restricted_or_disabled_never_produces_data(self):
        crawler = Mock()
        crawler.page.cookies.return_value = [{'name': 'session-id', 'value': 'test'}]
        output = 'AMAZON_SCRAPLING_RESULT=' + json.dumps({'status': 'restricted'})
        with patch.dict(os.environ, {'AMAZON_SCRAPLING_BACKUP': '1'}), patch('amazon.tv.scrapling_backup.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=output)):
            self.assertEqual(recover_detail(crawler, {'product_url': URL}), (None, 'restricted'))
        with patch.dict(os.environ, {'AMAZON_SCRAPLING_BACKUP': '0'}), patch('amazon.tv.scrapling_backup.subprocess.run') as run:
            self.assertEqual(recover_detail(crawler, {'product_url': URL}), (None, 'disabled'))
            run.assert_not_called()

    def test_lost_browser_session_does_not_use_guest_data(self):
        crawler = Mock()
        crawler.page.cookies.side_effect = RuntimeError('disconnected')
        with patch.dict(os.environ, {'AMAZON_SCRAPLING_BACKUP': '1'}), patch('amazon.tv.scrapling_backup.subprocess.run') as run:
            self.assertEqual(recover_detail(crawler, {'product_url': URL}), (None, 'session_cookies_unavailable'))
            run.assert_not_called()

    def test_failed_browser_retries_reach_backup_and_save_once(self):
        product = {'product_url': URL}
        recovered = {'product_url': URL, 'final_sku_price': '$10'}
        crawler = Mock()
        crawler.initialize.return_value = True
        crawler.load_product_list.return_value = [product]
        crawler.crawl_detail.side_effect = [RuntimeError('network')] * 3
        crawler.restart_browser.return_value = True
        crawler.save_to_retail_com.return_value = True
        crawler.detail_report = {'detail_records': 0, 'saved_records': 0, 'listing_only_records': 0, 'run_errors': []}
        crawler.test_mode = True
        crawler.batch_id = 'test'
        with patch('amazon.tv.amazon_tv_dt.time.sleep'), patch('amazon.tv.amazon_tv_dt.scrapling_recover_detail', return_value=(recovered, 'partial:final_sku_price')) as backup:
            self.assertTrue(AmazonTVDetailCrawler.run(crawler))
        backup.assert_called_once_with(crawler, product)
        crawler.save_to_retail_com.assert_called_once_with(recovered)
        self.assertEqual(crawler.detail_report['scrapling_partial_records'], 1)
        self.assertEqual(crawler.detail_report['detail_records'], 0)

    def test_security_screen_never_reaches_backup(self):
        product = {'product_url': URL}
        crawler = Mock()
        crawler.initialize.return_value = True
        crawler.load_product_list.return_value = [product]
        crawler.crawl_detail.side_effect = ContinueShoppingBlocked('security screen')
        crawler.save_to_retail_com.return_value = True
        crawler.detail_report = {'detail_records': 0, 'saved_records': 0, 'listing_only_records': 0, 'run_errors': []}
        crawler.test_mode = True
        crawler.batch_id = 'test'
        with patch('amazon.tv.amazon_tv_dt.time.sleep'), patch('amazon.tv.amazon_tv_dt.scrapling_recover_detail') as backup:
            self.assertTrue(AmazonTVDetailCrawler.run(crawler))
        backup.assert_not_called()
        self.assertEqual(crawler.detail_report['listing_only_records'], 1)


if __name__ == '__main__':
    unittest.main()
