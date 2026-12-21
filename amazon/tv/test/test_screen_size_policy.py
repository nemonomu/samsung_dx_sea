import re
import unittest
from unittest.mock import Mock
from unittest.mock import patch
from types import MethodType

from lxml import html

from amazon.tv.amazon_tv_screen_size import (
    choose_screen_size, exact_item_model_number, normalize_size, title_size,
)


ASIN = 'B0HF1XFJKR'
TITLE = 'Samsung M70H Series 4K Vision AI Smart TV Bundle (50)'


def page(title=TITLE, option='50 Inches', specs=('85 inches',), asin=ASIN, model=None):
    rows = ''.join(f'<tr><th>Screen Size</th><td>{value}</td></tr>' for value in specs)
    model_row = (f'<tr><th>Item model number</th><td>{model}</td></tr>' if model else '')
    option_html = (f'<div id="variation_size_name"><span class="selection">{option}</span></div>'
                   if option is not None else '')
    return html.fromstring(f'<main><input id="ASIN" name="ASIN" value="{asin}">'
                           f'<h1 id="productTitle">{title}</h1>{option_html}'
                           f'<table>{rows}{model_row}</table></main>')


def choose(tree, title=TITLE, master='50 inches', requested=ASIN, landing=ASIN):
    return choose_screen_size(tree, title, master, requested, landing)


class ScreenSizePolicyTests(unittest.TestCase):
    def test_option_and_title_override_85_and_record_conflict(self):
        value, source, spec, evidence = choose(page())
        self.assertEqual((value, source, spec), ('50 inches', 'OPTION_TITLE', '85 inches'))
        self.assertEqual(evidence['reason'], 'option_spec_conflict')

    def test_matching_spec_and_option(self):
        self.assertEqual(choose(page(specs=('50 inches', '50 inches')))[0], '50 inches')

    def test_mismatched_title_size_uses_spec(self):
        title = 'Samsung 65-inch TV'
        result = choose(page(title=title), title=title)
        self.assertEqual(result[:3], ('85 inches', 'SCREEN_SIZE', '85 inches'))

    def test_multiple_title_sizes_use_spec(self):
        title = 'Samsung 50-inch / 65-inch TV'
        self.assertEqual(choose(page(title=title), title=title)[0], '85 inches')

    def test_listing_and_detail_name_must_match(self):
        result = choose(page(), title='a different product')
        self.assertEqual(result[0], '85 inches')
        self.assertIsNone(result[3]['option'])

    def test_redirect_different_asin_never_uses_page_or_master(self):
        result = choose(page(asin='B000000001'), landing='B000000001')
        self.assertIsNone(result[0])
        self.assertEqual(result[3]['reason'], 'asin_mismatch_or_unknown')

    def test_missing_or_conflicting_asin_never_matches(self):
        self.assertIsNone(choose(page(), requested=None)[0])
        self.assertIsNone(choose(page(asin='B000000001'))[0])

    def test_page_spec_precedes_master(self):
        result = choose(page(option=None, specs=('40 inches',)), master='23.8 inches')
        self.assertEqual(result[:2], ('40 inches', 'SCREEN_SIZE'))

    def test_master_is_used_only_when_page_size_missing(self):
        title = 'Samsung M70H Series Smart TV Bundle'
        result = choose(page(title=title, option=None, specs=()), title=title, master='50 inches')
        self.assertEqual(result[:2], ('50 inches', 'MST'))

    def test_option_title_used_when_spec_missing(self):
        self.assertEqual(choose(page(specs=()), master='65 inches')[0], '50 inches')

    def test_exact_retailer_title_without_option_or_spec_precedes_master(self):
        self.assertEqual(choose(page(option=None, specs=()), master='65 inches')[:2],
                         ('50 inches', 'TITLE'))

    def test_conflicting_top_and_bottom_not_arbitrarily_selected(self):
        result = choose(page(option=None, specs=('50 inches', '85 inches')))
        self.assertIsNone(result[0])
        self.assertEqual(result[3]['reason'], 'screen_size_positions_conflict')

    def test_127cm_is_50_inches(self):
        self.assertEqual(normalize_size('127 cm'), '50 inches')
        self.assertEqual(normalize_size('100 cm'), '39.37 inches')

    def test_dimension_and_model_number_are_not_screen_size(self):
        self.assertIsNone(normalize_size('43.7" W x 27.4" H'))
        self.assertIsNone(title_size('Samsung model QN50ABC TV'))

    def test_numeric_bounds_and_decimal_equality(self):
        self.assertEqual(normalize_size('50.0 inches'), '50 inches')
        self.assertEqual(normalize_size('10 inches'), '10 inches')
        self.assertEqual(normalize_size('150 inches'), '150 inches')
        self.assertIsNone(normalize_size('9.9 inches'))
        self.assertIsNone(normalize_size('150.1 inches'))

    def test_ambiguous_selected_options_are_not_used(self):
        tree = page(option='50 inches / 65 inches')
        self.assertEqual(choose(tree)[0], '85 inches')

    def test_model_number_only_from_exact_label(self):
        self.assertEqual(exact_item_model_number(page(model='UN50ABC123')), 'UN50ABC123')
        self.assertIsNone(exact_item_model_number(page(model='Sorry')))
        self.assertIsNone(exact_item_model_number(page()))


class DatabaseIsolationTests(unittest.TestCase):
    def make_crawler(self, existing):
        from amazon.tv.amazon_tv_dt import AmazonTVDetailCrawler
        obj = AmazonTVDetailCrawler.__new__(AmazonTVDetailCrawler)
        obj.account_name = 'Amazon'
        obj.db_conn = Mock()
        cursor = obj.db_conn.cursor.return_value
        cursor.fetchone.return_value = (existing, '50 inches', '2025', True)
        obj.ensure_db_connection = Mock(return_value=True)
        obj.safe_rollback = Mock()
        return obj, cursor

    def test_sorry_update_requires_verified_model_and_narrow_conditions(self):
        crawler, cursor = self.make_crawler('Sorry')
        crawler.upsert_item_mst({'item': ASIN, 'sku': 'UN50ABC123',
                                '_verified_sorry_model': 'UN50ABC123'})
        updates = [c for c in cursor.execute.call_args_list if 'UPDATE tv_item_mst' in c.args[0]]
        self.assertEqual(len(updates), 1)
        self.assertIn("lower(btrim(sku)) = 'sorry'", updates[0].args[0])
        self.assertIn('is_product = TRUE', updates[0].args[0])
        self.assertIn('count(*)', updates[0].args[0])

    def test_no_model_keeps_sorry_and_normal_sku_is_untouched(self):
        for old, model in [('Sorry', None), ('NORMAL123', 'UN50ABC123')]:
            with self.subTest(old=old):
                crawler, cursor = self.make_crawler(old)
                crawler.upsert_item_mst({'item': ASIN, 'sku': model,
                                        '_verified_sorry_model': model})
                self.assertFalse(any('UPDATE tv_item_mst' in c.args[0]
                                     for c in cursor.execute.call_args_list))

    def test_unresolved_screen_size_not_overwritten_during_existing_update(self):
        from amazon.tv.amazon_tv_dt_update import AmazonTVDetailUpdateCrawler
        crawler = AmazonTVDetailUpdateCrawler.__new__(AmazonTVDetailUpdateCrawler)
        crawler.db_conn = Mock()
        crawler.mode = crawler.MODE_ITEM_NULL
        crawler.test_mode = True
        self.assertTrue(crawler.save_to_retail_com({'id': 1, '_screen_size_unresolved': True}))
        sql = crawler.db_conn.cursor.return_value.execute.call_args.args[0]
        self.assertNotIn('screen_size = %s', sql)


class DetailIntegrationTests(unittest.TestCase):
    def crawl(self, landing_asin):
        from amazon.tv import amazon_tv_dt
        url = f'https://www.amazon.com/dp/{ASIN}'
        tree = page(asin=landing_asin)
        markup = html.tostring(tree, encoding='unicode')
        crawler = Mock(xpaths={})
        crawler.capture_base_dir = 'test-captures'
        crawler.batch_id = 'test'
        crawler.page.url = f'https://www.amazon.com/dp/{landing_asin}'
        crawler.page.html = markup
        crawler.page.run_js.side_effect = lambda script, *args: markup if 'outerHTML' in script else 0
        crawler.should_take_capture.return_value = False
        crawler.extract_final_sku_price.return_value = '$500'
        crawler.extract_item.side_effect = lambda value: re.search(r'/dp/([A-Z0-9]{10})', value).group(1)
        crawler.get_tv_specs_from_mst.return_value = ('50 inches', 'Sorry', '2025')
        crawler.extract_tv_sku.return_value = (None, None)
        crawler.extract_model_year.return_value = None
        crawler.extract_sku.return_value = ('Sorry', 'MST', None)
        crawler.extract_reviews_with_retry.return_value = (None, 0, False)
        crawler.extract_screen_size = MethodType(amazon_tv_dt.AmazonTVDetailCrawler.extract_screen_size, crawler)
        def resolve(product, product_url, previous_url):
            if landing_asin != ASIN:
                product['redirect'] = True
                product['item'] = landing_asin  # Simulate an unsafe rewrite by another caller.
            else:
                product['redirect'] = False
        crawler.resolve_loaded_product_url_for_tv.side_effect = resolve
        with patch.object(amazon_tv_dt.time, 'sleep'), patch('builtins.print'):
            return amazon_tv_dt.AmazonTVDetailCrawler.crawl_detail(
                crawler, {'item': ASIN, 'product_url': url, 'retailer_sku_name': TITLE}
            )

    def test_matching_asin_saves_option_value(self):
        self.assertEqual(self.crawl(ASIN)['screen_size'], '50 inches')

    def test_redirect_item_rewrite_never_relabels_wrong_page_size(self):
        result = self.crawl('B000000001')
        self.assertTrue(result['redirect'])
        self.assertNotIn('screen_size', result)
        self.assertEqual(result['_detail_skip'], 'asin_mismatch')
        self.assertTrue(result['_screen_size_unresolved'])


if __name__ == '__main__':
    unittest.main()
