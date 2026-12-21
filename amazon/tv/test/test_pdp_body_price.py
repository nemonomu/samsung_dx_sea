import unittest
from unittest.mock import Mock, patch

from amazon.tv import amazon_tv_dt
from amazon.tv.amazon_tv_cart_price import CartPriceParseError
from DrissionPage.errors import ContextLostError, PageDisconnectedError
from lxml import html


class PdpBodyPriceTests(unittest.TestCase):
    def crawl(self, xpath_price, body_prices, cart_price):
        result, crawler = self.crawl_detail(xpath_price, body_prices, cart_price)
        crawler.extract_tv_sku.assert_called()
        crawler.extract_reviews_with_retry.assert_called_once()
        return result['final_sku_price'], crawler.resolve_hidden_price_from_cart

    def crawl_detail(self, xpath_price, body_prices, cart_price, *,
                     page_specs=(None, None, None), master_specs=(None, None, None)):
        asin = 'B0FV57TPWT'
        url = f'https://www.amazon.com/dp/{asin}'
        crawler = Mock(xpaths={}, product_type='TV')
        crawler.capture_base_dir = 'test-captures'
        crawler.batch_id = 'test'
        crawler.page.url = url
        crawler.extract_item.return_value = asin
        crawler.page.html = '<main><input id="ASIN" name="ASIN" value="B0FV57TPWT"></main>'
        def run_js(script, *args):
            if 'document.querySelectorAll(\'button\')' in script:
                return 0
            if 'outerHTML' in script:
                return crawler.page.html
            if isinstance(body_prices, Exception):
                raise body_prices
            return body_prices
        crawler.page.run_js.side_effect = run_js
        crawler.should_take_capture.return_value = False
        crawler.extract_final_sku_price.return_value = xpath_price
        crawler.get_tv_specs_from_mst.return_value = master_specs
        page_size, page_sku, page_year = page_specs
        crawler.extract_tv_sku.side_effect = (
            lambda tree, section: (page_sku, 'Model Number') if tree is not None else (None, None)
        )
        crawler.extract_sku.side_effect = amazon_tv_dt.AmazonBaseCrawler.extract_sku.__get__(crawler)
        crawler.extract_screen_size.return_value = (page_size, 'Details' if page_size else None, 'screen_size')
        crawler.extract_model_year.return_value = page_year
        crawler.extract_reviews_with_retry.return_value = (None, 0, False)
        crawler.resolve_hidden_price_from_cart.side_effect = (
            cart_price if isinstance(cart_price, Exception)
            else lambda tree, *_: (cart_price, False, None, tree, None)
        )
        with patch.object(amazon_tv_dt.time, 'sleep'), patch('builtins.print'):
            result = amazon_tv_dt.AmazonTVDetailCrawler.crawl_detail(
                crawler, {'item': asin, 'product_url': url}
            )
        return result, crawler

    def test_complete_retailer_specs_skip_master_lookup(self):
        result, crawler = self.crawl_detail(
            '$89.99', None, None,
            page_specs=('40 inches', 'RETAILER-MODEL', '2026'),
            master_specs=('23.8 inches', 'OLD-MODEL', '2025'),
        )
        crawler.get_tv_specs_from_mst.assert_not_called()
        self.assertEqual((result['screen_size'], result['sku'], result['model_year']),
                         ('40 inches', 'RETAILER-MODEL', '2026'))

    def test_master_only_fills_missing_retailer_fields(self):
        result, crawler = self.crawl_detail(
            '$89.99', None, None,
            page_specs=('40 inches', None, '2026'),
            master_specs=('23.8 inches', 'OLD-MODEL', '2025'),
        )
        crawler.get_tv_specs_from_mst.assert_called_once_with('B0FV57TPWT')
        self.assertEqual((result['screen_size'], result['sku'], result['model_year']),
                         ('40 inches', 'OLD-MODEL', '2026'))

    def test_selected_screen_size_precedes_other_sizes(self):
        crawler = amazon_tv_dt.AmazonTVDetailCrawler.__new__(amazon_tv_dt.AmazonTVDetailCrawler)
        title = 'Samsung M70H TV Bundle (50)'
        tree = html.fromstring(
            f'<main><h1 id="productTitle">{title}</h1>'
            '<span id="inline-twister-expanded-dimension-text-size_name">50 Inches</span>'
            '<table><tr><th>Screen Size</th><td>85 inches</td></tr></table></main>'
        )
        result = crawler.extract_screen_size(title, tree, requested_asin='B0HF1XFJKR', landing_asin='B0HF1XFJKR')
        self.assertEqual(result, ('50 inches', 'OPTION_TITLE', 'option_spec_conflict'))

    def test_javascript_error_continues_cart_specs_and_reviews(self):
        price, cart = self.crawl(None, RuntimeError('JavaScript evaluation failed'), '$89.99')
        self.assertEqual(price, '$89.99')
        cart.assert_called_once()

    def test_javascript_and_cart_price_failure_still_collects_specs_and_reviews(self):
        price, cart = self.crawl(None, RuntimeError('JS failed'), CartPriceParseError('ambiguous offer'))
        self.assertIsNone(price)
        cart.assert_called_once()

    def test_browser_context_and_timeout_errors_reach_product_recovery(self):
        for error in (PageDisconnectedError(), ContextLostError(), TimeoutError(), RuntimeError('DOM timeout')):
            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                self.crawl(None, error, '$89.99')

    def test_visible_body_price_does_not_need_a_buying_option_or_cart(self):
        price, cart = self.crawl(None, ['$ 149.99', '$149.99'], CartPriceParseError('ambiguous offer'))
        self.assertEqual(price, '$149.99')
        cart.assert_not_called()

    def test_keeps_existing_xpath_price_and_explicit_unavailable_status(self):
        price, cart = self.crawl('$119.99', ['$149.99'], None)
        self.assertEqual(price, '$119.99')
        cart.assert_not_called()
        unavailable = 'Currently unavailable.'
        price, cart = self.crawl(unavailable, ['$149.99'], unavailable)
        self.assertEqual(price, unavailable)
        self.assertEqual(cart.call_args.args[-1], unavailable)

    def test_no_visible_price_keeps_exact_cart_resolution(self):
        price, cart = self.crawl(None, [], '$89.99')
        self.assertEqual(price, '$89.99')
        self.assertIsNone(cart.call_args.args[-1])

    def test_ambiguous_or_malformed_body_price_is_never_saved(self):
        for prices in (['$149.99', '$142.49'], ['Currently unavailable.']):
            with self.subTest(prices=prices):
                price, _ = self.crawl(None, prices, CartPriceParseError('ambiguous offer'))
                self.assertIsNone(price)
