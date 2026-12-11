import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from DrissionPage.errors import ContextLostError, PageDisconnectedError

from amazon.tv import continue_shopping
from amazon.tv.continue_shopping import ContinueShoppingBlocked, ContinueShoppingRetry, handle_product_interstitial
from common.amazon_base import AmazonBaseCrawler
from amazon.tv.amazon_tv_dt import AmazonTVDetailCrawler


URL = 'https://www.amazon.com/dp/B012345678'


class Page:
    def __init__(self, after_url=URL, after_html='<span id="productTitle">TV</span>', security=False):
        self.url = 'https://www.amazon.com/interstitial'
        self.title = 'Amazon'
        self.html = '<button>Continue shopping</button>' + ('<p>Press and hold</p>' if security else '')
        self.after_url, self.after_html = after_url, after_html
        self.clicked = False

    def run_js(self, script, *args):
        return 0 if self.clicked else 1

    def ele(self, selector, timeout=0):
        return self

    def click(self):
        self.clicked = True
        self.url, self.html = self.after_url, self.after_html

    def get_screenshot(self, path):
        Path(path).write_bytes(b'png')


HUMAN_CHECKPOINT = (
    '<form action="/checkpoint/validate?token=SECRET_QUERY" method="post">'
    '<input type="hidden" name="token" value="SECRET_VALUE">'
    '<label for="continueCheck"><input type="checkbox" id="continueCheck" name="continueCheck" value="true">'
    '<span>I am human</span></label><button{marker}>Continue shopping</button></form>'
)


class Clickable:
    def __init__(self, action):
        self.action = action

    def click(self):
        return self.action()


class HumanPage:
    """Amazon 'Check the box to continue' page shown `shows` times before the product page."""

    def __init__(self, shows=1, extra='', ignored_button_clicks=0):
        self.shows, self.extra, self.ignored = shows, extra, ignored_button_clicks
        self.url = 'https://www.amazon.com/checkpoint/continue?token=abc'
        self.title = 'Amazon.com'
        self.checked, self.marker = False, None
        self.box_clicks = self.button_clicks = 0

    @property
    def html(self):
        if self.shows <= 0:
            return '<span id="productTitle">TV</span>'
        marker = f' data-continue-recovery="{self.marker}"' if self.marker else ''
        return HUMAN_CHECKPOINT.replace('{marker}', marker) + self.extra

    def run_js(self, script, *args):
        if script is continue_shopping._CHECKED_JS:
            return self.checked if self.shows > 0 else None
        if self.shows <= 0:
            return 0
        self.marker = args[0]
        return -2

    def ele(self, selector, timeout=0):
        if 'continueCheck' in selector:
            return Clickable(self.click_box)
        if 'data-continue-recovery' in selector:
            return Clickable(self.click_button)
        return None

    def click_box(self):
        self.box_clicks += 1
        self.checked = not self.checked

    def click_button(self):
        self.button_clicks += 1
        if not self.checked or self.ignored > 0:
            self.ignored -= 1
            return None
        self.shows -= 1
        self.checked, self.marker = False, None
        if self.shows <= 0:
            self.url = URL
        return None

    def get_screenshot(self, path):
        Path(path).write_bytes(b'png')


class HumanCheckpointTests(unittest.TestCase):
    def setUp(self):
        continue_shopping._human_form_logged = False
        patcher = patch('amazon.tv.continue_shopping.time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_page(self, page, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            try:
                return handle_product_interstitial(page, URL, folder, **kwargs)
            finally:
                self.screenshots = len(list(Path(folder).glob('*.png')))

    def test_checkbox_is_checked_and_exact_product_verified(self):
        page = HumanPage(shows=1)
        self.assertTrue(self.run_page(page))
        self.assertEqual((page.box_clicks, page.button_clicks), (1, 1))
        self.assertEqual(page.url, URL)

    def test_checkpoint_shown_twice_is_passed_again(self):
        page = HumanPage(shows=2)
        self.assertTrue(self.run_page(page))
        self.assertEqual((page.box_clicks, page.button_clicks), (2, 2))

    def test_checkpoint_persisting_after_five_attempts_is_blocked(self):
        page = HumanPage(shows=99)
        with self.assertRaises(ContinueShoppingBlocked) as caught:
            self.run_page(page)
        self.assertIn('after 5 attempts', str(caught.exception))
        self.assertEqual(page.button_clicks, 5)
        self.assertEqual(self.screenshots, 1)

    def test_checked_box_is_not_clicked_again_when_page_does_not_change(self):
        page = HumanPage(shows=1, ignored_button_clicks=1)
        self.assertTrue(self.run_page(page, timeout=0.01))
        self.assertEqual((page.box_clicks, page.button_clicks), (1, 2))

    def test_captcha_text_on_checkpoint_is_not_clicked(self):
        page = HumanPage(shows=1, extra='<p>Enter the characters you see below</p>')
        with self.assertRaises(ContinueShoppingBlocked):
            self.run_page(page)
        self.assertEqual((page.box_clicks, page.button_clicks), (0, 0))

    def test_validate_form_is_security_only_without_human_checkpoint(self):
        source = HUMAN_CHECKPOINT.replace('{marker}', '')
        self.assertTrue(continue_shopping._security_page(source, 'Amazon.com'))
        self.assertFalse(continue_shopping._security_page(source, 'Amazon.com', allow_human_checkpoint=True))
        self.assertTrue(continue_shopping._security_page(
            '<form action="/checkpoint/validate"></form>', 'Amazon.com', allow_human_checkpoint=True))

    def test_form_is_logged_once_without_values(self):
        with patch('builtins.print') as printed:
            self.assertTrue(self.run_page(HumanPage(shows=2)))
        lines = [str(call.args[0]) for call in printed.call_args_list if call.args]
        form_lines = [line for line in lines if 'human checkpoint form' in line]
        self.assertEqual(form_lines, ['[CONTINUE SHOPPING] human checkpoint form: action=/checkpoint/validate '
                                      'method=post inputs=[hidden:token, checkbox:continueCheck, button:]'])
        self.assertFalse(any('SECRET' in line for line in lines))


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
            with self.assertRaises(ContinueShoppingBlocked):
                handle_product_interstitial(page, URL, folder)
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

    def test_checkpoint_after_click_is_deferred(self):
        page = Page(after_html='<form action="/checkpoint/validate"></form>')
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ContinueShoppingBlocked):
                handle_product_interstitial(page, URL, folder)

    def test_navigation_context_loss_is_rechecked_in_the_same_tab(self):
        page = Page()
        page.click = Mock(side_effect=[None])
        page.url = URL
        page.html = '<span id="productTitle">TV</span>'
        with tempfile.TemporaryDirectory() as folder, patch(
            'amazon.tv.continue_shopping._security_page', side_effect=[False, ContextLostError(), False]
        ), patch('amazon.tv.continue_shopping.time.sleep'):
            self.assertTrue(handle_product_interstitial(page, URL, folder))
        page.click.assert_called_once_with()

    def test_blocked_product_is_not_retried_and_the_next_product_is_collected(self):
        crawler = Mock()
        blocked = {'product_url': URL}
        next_product = {'product_url': 'https://www.amazon.com/dp/B087654321'}
        detail = {**next_product, 'final_sku_price': '$20'}
        crawler.load_product_list.return_value = [blocked, next_product]
        crawler.crawl_detail.side_effect = [ContinueShoppingBlocked('human verification'), detail]
        crawler.detail_report = {'detail_records': 0, 'saved_records': 0,
                                 'listing_only_records': 0, 'run_errors': []}
        crawler.test_mode = True
        crawler.batch_id = 'test'
        with patch('amazon.tv.amazon_tv_dt.time.sleep'):
            self.assertTrue(AmazonTVDetailCrawler.run(crawler))
        crawler.restart_browser.assert_not_called()
        self.assertEqual(crawler.crawl_detail.call_count, 2)
        self.assertEqual(crawler.detail_report['listing_only_records'], 1)
        self.assertEqual(crawler.detail_report['detail_records'], 1)
        crawler.save_to_retail_com.assert_any_call(detail)

    def test_rejected_click_uses_product_retry_and_saves_screenshot(self):
        page = Page()
        page.click = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ContinueShoppingRetry):
                handle_product_interstitial(page, URL, folder)
            self.assertEqual(len(list(Path(folder).glob('*.png'))), 1)

    def test_click_exception_uses_product_retry(self):
        page = Page()
        page.click = Mock(side_effect=RuntimeError('disconnected'))
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ContinueShoppingRetry):
                handle_product_interstitial(page, URL, folder)
            self.assertEqual(len(list(Path(folder).glob('*.png'))), 1)

    def test_repeated_interstitial_goes_to_existing_retry(self):
        page = Page(after_url='https://www.amazon.com/interstitial',
                    after_html='<button>Continue shopping</button>')
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ContinueShoppingRetry):
                handle_product_interstitial(page, URL, folder, timeout=0)
            self.assertTrue(page.clicked)
            self.assertEqual(len(list(Path(folder).glob('*.png'))), 1)

    def test_disconnected_browser_is_not_mistaken_for_no_interstitial(self):
        page = Page()
        page.run_js = Mock(side_effect=PageDisconnectedError())
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PageDisconnectedError):
                handle_product_interstitial(page, URL, folder)

    def test_security_guard_error_after_click_is_not_swallowed(self):
        class Guarded(Page):
            @property
            def html(self):
                if self.clicked:
                    raise TimeoutError('restricted')
                return '<button>Continue shopping</button>'

            @html.setter
            def html(self, value):
                pass

            def click(self):
                self.clicked = True

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(TimeoutError):
                handle_product_interstitial(Guarded(), URL, folder)

    def test_restart_does_not_preload_retry_or_next_product(self):
        for error in (ContinueShoppingRetry('click rejected'), RuntimeError('DOM timeout')):
            with self.subTest(error=error):
                crawler = Mock()
                crawler.initialize.return_value = True
                crawler.load_product_list.return_value = [
                    {'product_url': URL}, {'product_url': 'https://www.amazon.com/dp/B087654321'},
                ]
                crawler.crawl_detail.side_effect = [error, {'final_sku_price': '$10'}, {'final_sku_price': '$20'}]
                crawler.restart_browser.return_value = True
                crawler.save_to_retail_com.return_value = True
                crawler.detail_report = {'detail_records': 0, 'saved_records': 0,
                    'listing_only_records': 0, 'run_errors': []}
                crawler.test_mode = True
                crawler.batch_id = 'test'
                with unittest.mock.patch('amazon.tv.amazon_tv_dt.time.sleep'):
                    self.assertTrue(AmazonTVDetailCrawler.run(crawler))
                crawler.restart_browser.assert_called_once_with()
                self.assertEqual(crawler.crawl_detail.call_count,
                    3 if isinstance(error, ContinueShoppingRetry) else 2)

    def test_retry_listing_only_result_does_not_end_retry_early(self):
        product = {'product_url': URL}
        crawler = Mock()
        crawler.initialize.return_value = True
        crawler.load_product_list.return_value = [product]
        crawler.crawl_detail.side_effect = [ContinueShoppingRetry('click rejected'), product, {'final_sku_price': '$10'}]
        crawler.restart_browser.return_value = True
        crawler.save_to_retail_com.return_value = True
        crawler.detail_report = {'detail_records': 0, 'saved_records': 0,
            'listing_only_records': 0, 'run_errors': []}
        crawler.test_mode = True
        crawler.batch_id = 'test'
        with unittest.mock.patch('amazon.tv.amazon_tv_dt.time.sleep'):
            self.assertTrue(AmazonTVDetailCrawler.run(crawler))
        self.assertEqual(crawler.crawl_detail.call_count, 3)
        crawler.save_to_retail_com.assert_called_once_with({'final_sku_price': '$10'})

    def test_security_screen_during_retry_is_not_retried_again(self):
        product = {'product_url': URL}
        crawler = Mock()
        crawler.initialize.return_value = True
        crawler.load_product_list.return_value = [product]
        crawler.crawl_detail.side_effect = [ContinueShoppingRetry('click rejected'), ContinueShoppingBlocked('security screen')]
        crawler.restart_browser.return_value = True
        crawler.save_to_retail_com.return_value = True
        crawler.detail_report = {'detail_records': 0, 'saved_records': 0,
            'listing_only_records': 0, 'run_errors': []}
        crawler.test_mode = True
        crawler.batch_id = 'test'
        with unittest.mock.patch('amazon.tv.amazon_tv_dt.time.sleep'):
            self.assertTrue(AmazonTVDetailCrawler.run(crawler))
        crawler.restart_browser.assert_called_once_with()
        self.assertEqual(crawler.crawl_detail.call_count, 2)
        self.assertEqual(crawler.detail_report['listing_only_records'], 1)


if __name__ == '__main__':
    unittest.main()
