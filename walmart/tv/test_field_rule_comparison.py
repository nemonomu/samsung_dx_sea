"""Compare the original and new clients on identical retained detail inputs."""
import copy
import json
import re
import unittest
from pathlib import Path
from unittest.mock import Mock

from walmart.tv.lab_next_data import WalmartLabClient
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.wmart_tv_next_data import WalmartNextDataClient, extract_next_data, get_initial_data

CAPTURE = Path('C:/Users/User/Desktop/크롤러/검증/walmart_zip_11581_20261116/17309421750_browser.html')
ITEM = '17309421750'
URL = 'https://www.walmart.com/ip/' + ITEM


@unittest.skipUnless(CAPTURE.is_file(), 'saved Walmart input unavailable')
class FieldRuleComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = CAPTURE.read_text(encoding='utf-8')
        cls.data = extract_next_data(cls.body)

    def crawler(self):
        crawler = WalmartTVDetailCrawler.__new__(WalmartTVDetailCrawler)
        crawler._env_bool = lambda name, default=False: False if name == 'WALMART_TV_SIMILAR_JSON_FALLBACK' else default
        crawler.collect_reviews_next_data = lambda item, count, inline, product, **kw: (
            None, {'count_of_reviews': count, 'star_rating': kw.get('star_rating'),
                   'count_of_star_ratings': kw.get('count_of_star_ratings')}, False)
        return crawler

    def compare(self, data, original_name, final_url=None, requested_item=ITEM):
        url = 'https://www.walmart.com/ip/' + requested_item
        final_url = final_url or url
        body, count = re.subn(r'(<script\b[^>]*\bid=["\x27]__NEXT_DATA__["\x27][^>]*>).*?(</script\s*>)',
                              lambda match: match.group(1) + json.dumps(data) + match.group(2),
                              self.body, count=1, flags=re.I | re.S)
        self.assertEqual(count, 1)
        original = WalmartNextDataClient(direct_enabled=True)
        original.fetch_direct_html = Mock(return_value=({'source': 'direct', 'status': 200,
                                                         'blocked': False, 'final_url': final_url}, body))
        original.fetch_zenrows_html = Mock(return_value=({'source': 'zenrows_static',
                                                         'status': 503}, ''))
        transport = Mock(route='scrapling', current_route='scrapling')
        def request(url, accept, max_attempts):
            valid = accept(data, final_url)
            return {'data': data if valid else None, 'html': body if valid else '',
                    'final_url': final_url, 'attempts': [{'route': 'scrapling', 'valid': valid}]}
        transport.request_primary.side_effect = request
        revised = WalmartLabClient(transport, 'primary')
        product = {'product_url': url, 'retailer_sku_name': original_name,
                   'page_type': 'main', 'pick_up_availability': 'Available',
                   'fastest_delivery': 'Tomorrow', 'delivery_availability': 'Available',
                   'sku_status': 'In stock', 'available_quantity_for_purchase': '2',
                   'inventory_status': 'Available', 'main_rank': 7, 'bsr_rank': 3,
                   'calendar_week': '2026-W48'}
        kwargs = dict(mst_specs={requested_item: ('65 inches', 'MASTER-123'),
                                 '99999999999': ('65 inches', 'MASTER-123')},
                      record_errors=False, collect_spec_diff=False, log=False)
        first = self.crawler().crawl_detail_next_data(product, next_data_client=original, **kwargs)
        second = self.crawler().crawl_detail_next_data(product, next_data_client=revised, **kwargs)
        def fields(row):
            return {key: value for key, value in row.items() if not key.startswith('_')} if row else None
        self.assertEqual(fields(first), fields(second))
        return first, second

    def test_same_id_all_fields_match(self):
        for item in ('17309421750', '20008614541', '20272208349'):
            for kind in ('browser', 'selected'):
                path = CAPTURE.parent / f'{item}_{kind}.html'
                with self.subTest(item=item, capture=kind):
                    if not path.is_file():
                        self.skipTest('additional saved Walmart input unavailable')
                    self.body = path.read_text(encoding='utf-8')
                    data = extract_next_data(self.body)
                    original, revised = self.compare(data, get_initial_data(data)['product']['name'],
                                                     requested_item=item)
                    self.assertEqual(original['sku'], 'MASTER-123')
                    self.assertEqual((original['main_rank'], original['bsr_rank']), (7, 3))
                    self.assertEqual(original['fastest_delivery'], 'Tomorrow')

    def test_redirect_same_name_and_different_name_match_existing_rule(self):
        data = copy.deepcopy(self.data)
        product = get_initial_data(data)['product']
        original_name = product['name']
        product['usItemId'] = '99999999999'
        final_url = 'https://www.walmart.com/ip/99999999999'
        original, revised = self.compare(data, original_name, final_url)
        self.assertEqual(original['item'], '99999999999')
        product['name'] = 'Completely unrelated television'
        original, revised = self.compare(data, original_name, final_url)
        self.assertIsNone(original)

    def test_product_id_without_us_item_id_matches_existing_rule(self):
        data = copy.deepcopy(self.data)
        product = get_initial_data(data)['product']
        product.pop('usItemId', None)
        product.pop('canonicalUrl', None)
        product['id'] = ITEM
        original, revised = self.compare(data, product['name'])
        self.assertEqual(original['item'], ITEM)


if __name__ == '__main__':
    unittest.main()
