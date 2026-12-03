import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from amazon.tv.continue_shopping import handle_product_interstitial
from common.amazon_base import AmazonBaseCrawler


URL = 'https://www.amazon.com/dp/B012345678'


class Page:
    def __init__(self, after_url=URL, after_html='<span id="productTitle">TV</span>', security=False):
        self.url = 'https://www.amazon.com/interstitial'
        self.title = 'Amazon'
        self.html = '<button>Continue shopping</button>' + ('<p>Press and hold</p>' if security else '')
        self.after_url, self.after_html = after_url, after_html
        self.clicked = False

    def run_js(self, script):
        return 0 if self.clicked else 1

    def ele(self, selector, timeout=0):
        return self

    def click(self):
        self.clicked = True
        self.url, self.html = self.after_url, self.after_html

    def get_screenshot(self, path):
        Path(path).write_bytes(b'png')


class ContinueShoppingTests(unittest.TestCase):
    def test_exact_product_after_click(self):
        page = Page()
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(handle_product_interstitial(page, URL, folder))
            self.assertTrue(page.clicked)

    def test_wrong_product_screenshot(self):
        page = Page(after_url='https://www.amazon.com/dp/B087654321')
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(handle_product_interstitial(page, URL, folder))
            self.assertEqual(len(list(Path(folder).glob('*.png'))), 1)

    def test_security_screen_is_not_clicked(self):
        page = Page(security=True)
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(handle_product_interstitial(page, URL, folder))
            self.assertFalse(page.clicked)
            self.assertEqual(len(list(Path(folder).glob('*.png'))), 1)

    def test_absent_button_is_not_handled(self):
        page = Page()
        page.run_js = Mock(return_value=0)
        self.assertIsNone(handle_product_interstitial(page, URL, 'unused'))
        self.assertFalse(page.clicked)

    def test_continue_is_checked_after_existing_error_recovery(self):
        crawler = Mock()
        crawler.is_throttled.return_value = False
        crawler.is_sorry_page.side_effect = [True, False]
        crawler.check_and_handle_sorry_page.return_value = True
        check = Mock(side_effect=[None, True, None, None])
        self.assertTrue(AmazonBaseCrawler.recover_amazon_pages(crawler, continue_handler=check))
        self.assertEqual(check.call_count, 4)


if __name__ == '__main__':
    unittest.main()
