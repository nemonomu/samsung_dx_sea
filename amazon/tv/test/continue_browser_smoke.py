"""Local HTTP fixture using the real DrissionPage browser and detail method; no DB."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
from urllib.parse import urlsplit
import tempfile

from DrissionPage import ChromiumOptions, ChromiumPage
from amazon.tv import amazon_tv_dt
from amazon.tv.continue_shopping import ContinueShoppingBlocked, handle_product_interstitial
from common.amazon_base import AmazonBaseCrawler

ASIN = 'B012345678'
URL = 'https://www.amazon.com/dp/' + ASIN


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/security':
            body = '<p>Press and hold</p><button>Continue shopping</button>'
        elif self.path == '/interstitial':
            body = '<button onclick="location.href=\'/dp/B012345678\'">Continue <span>shopping</span></button>'
        else:
            body = '<span id="productTitle">Fixture TV</span><span id="price">$119.99</span>'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        print('FIXTURE HTTP:', args[0] % args[1:], flush=True)


class FixturePage:
    def __init__(self, page, base):
        self.page, self.base = page, base

    @property
    def url(self):
        path = urlsplit(self.page.url).path
        return 'https://www.amazon.com' + path

    def get(self, url):
        self.page.get(self.base + '/interstitial')

    def __getattr__(self, name):
        return getattr(self.page, name)


server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
Thread(target=server.serve_forever, daemon=True).start()
options = ChromiumOptions().auto_port().headless()
options.set_browser_path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
options.set_argument('--no-proxy-server')
browser = ChromiumPage(options)
try:
    page = FixturePage(browser, 'http://127.0.0.1:' + str(server.server_port))
    crawler = Mock(xpaths={})
    crawler.page = page
    crawler.is_throttled.return_value = False
    crawler.is_sorry_page.return_value = False
    crawler.recover_amazon_pages.side_effect = lambda continue_handler: AmazonBaseCrawler.recover_amazon_pages(
        crawler, continue_handler=continue_handler)
    crawler.batch_id = 'fixture'
    crawler._first_detail_html_saved = True
    crawler.should_take_capture.return_value = False
    crawler.get_tv_specs_from_mst.return_value = (None, None, None)
    crawler.extract_sku.return_value = (None, None, None)
    crawler.extract_screen_size.return_value = (None, None, None)
    crawler.extract_reviews_with_retry.return_value = (None, 0, False)
    crawler.safe_extract_chain.side_effect = lambda tree, field: (
        tree.xpath('string(//*[@id="price"])') if field == 'final_sku_price' else None)
    crawler.extract_final_sku_price.side_effect = lambda tree: AmazonBaseCrawler.extract_final_sku_price(crawler, tree)
    with tempfile.TemporaryDirectory() as folder:
        crawler.capture_base_dir = folder
        result = amazon_tv_dt.AmazonTVDetailCrawler.crawl_detail(crawler, {'item': ASIN, 'product_url': URL})
        assert page.url == URL, page.url
        assert result['final_sku_price'] == '$119.99', result
        print('LOCAL FIXTURE: browser click, exact PDP and real detail price extraction passed')
        browser.get(page.base + '/interstitial')
        assert handle_product_interstitial(page, 'https://www.amazon.com/dp/B087654321', folder) is False
        browser.get(page.base + '/security')
        try:
            handle_product_interstitial(page, URL, folder)
            raise AssertionError('security page was not blocked')
        except ContinueShoppingBlocked:
            pass
        from pathlib import Path
        images = list(Path(folder).glob('*.png'))
        assert len(images) == 2 and all(p.stat().st_size > 100 for p in images)
        print('LOCAL FIXTURE: mismatch and security screenshots passed')
finally:
    browser.quit()
    server.shutdown()
