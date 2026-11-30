"""Exercise recommendation priority through the actual detail collector, offline."""
import unittest
from unittest.mock import Mock, patch

from walmart.tv.lab_next_data import WalmartLabClient
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.wmart_tv_next_data import parse_detail_product

URL = 'https://www.walmart.com/ip/123'
INITIAL_HTML = '<html><body><div id="initial-offer-marker">original PDP</div></body></html>'


def payload(with_recommendation=False):
    content = {'product': {'usItemId': '123', 'name': 'Example television model',
                           'priceInfo': {'currentPrice': {'priceString': '$100.00'}}}}
    if with_recommendation:
        content['contentLayout'] = {'modules': [{'type': 'ItemCarousel', 'configs': {
            'title': 'See similar items', 'products': [{'usItemId': '456', 'name': 'Original recommendation TV'}]}}]}
    return {'query': {}, 'props': {'pageProps': {'initialData': {'data': content}}}}


def make_crawler():
    crawler = WalmartTVDetailCrawler.__new__(WalmartTVDetailCrawler)
    crawler.extract_sku = Mock(return_value=(None, None, None, None, None))
    crawler.extract_screen_size = Mock(return_value=(None, None, None, None))
    crawler.extract_model_year = Mock(return_value=None)
    crawler.collect_reviews_next_data = Mock(return_value=(None, {}, True))
    return crawler


class SimilarPriorityTests(unittest.TestCase):
    def make_client(self, *, source='scrapling', with_recommendation=False):
        transport = Mock(route=source, current_route=source)
        data = payload(with_recommendation)

        def primary(url, accept, max_attempts=3):
            self.assertTrue(accept(data, URL))
            return {'data': data, 'html': INITIAL_HTML, 'final_url': URL,
                    'attempts': [{'route': source, 'valid': True}]}

        transport.request_primary.side_effect = primary
        client = WalmartLabClient(transport, 'primary')
        client.fetch_zenrows_json_response = Mock(side_effect=AssertionError('primary called ZenRows'))
        return client, transport

    def collect(self, client):
        crawler = make_crawler()
        with patch('walmart.tv.wmart_tv_dt.parse_detail_product', wraps=parse_detail_product) as parse:
            row = crawler.crawl_detail_next_data(
                {'product_url': URL, 'retailer_sku_name': 'Example television model'},
                next_data_client=client, mst_specs={}, log=False, record_errors=False,
                collect_spec_diff=False)
        self.assertIsNotNone(row)
        self.assertEqual(parse.call_args.kwargs['html_text'], INITIAL_HTML)
        return row

    def test_initial_pdp_recommendations_win_over_rendered_metadata(self):
        client, transport = self.make_client(source='seleniumbase_chrome', with_recommendation=True)
        transport.capture_similar.return_value = {'names': 'Later rendered recommendation', 'status': 'ok', 'meta': {}}
        row = self.collect(client)
        self.assertEqual(row['retailer_sku_name_similar'], 'Original recommendation TV')
        client.fetch_zenrows_json_response.assert_not_called()

    def test_rendered_metadata_is_used_before_another_navigation(self):
        client, transport = self.make_client(source='seleniumbase_chrome')
        transport.capture_similar.return_value = {'names': 'Rendered recommendation TV', 'status': 'ok', 'meta': {}}
        row = self.collect(client)
        self.assertEqual(row['retailer_sku_name_similar'], 'Rendered recommendation TV')
        self.assertEqual(transport.capture_similar.call_count, 1)
        self.assertTrue(transport.capture_similar.call_args.kwargs['reuse'])
        self.assertEqual(transport.capture_similar.call_args.kwargs['initial_html'], INITIAL_HTML)

    def test_missing_pdp_uses_browser_then_defers_failed_capture(self):
        client, transport = self.make_client()
        transport.capture_similar.return_value = {'names': None, 'status': 'unverified',
                                                   'meta': {'reason': 'browser_unavailable'}}
        row = self.collect(client)
        self.assertIsNone(row['retailer_sku_name_similar'])
        self.assertTrue(client.similar_deferred)
        self.assertEqual(transport.capture_similar.call_args.kwargs['wait_seconds'], 5)
        self.assertFalse(transport.capture_similar.call_args.kwargs['reuse'])
        client.fetch_zenrows_json_response.assert_not_called()

    def test_confirmed_not_provided_is_not_an_access_failure(self):
        client, transport = self.make_client()
        transport.capture_similar.return_value = {'names': None, 'status': 'not_provided',
                                                   'meta': {'reason': 'confirmed_absent'}}
        row = self.collect(client)
        self.assertIsNone(row['retailer_sku_name_similar'])
        self.assertFalse(client.similar_deferred)
        client.fetch_zenrows_json_response.assert_not_called()

    def test_only_backup_phase_uses_zenrows_json(self):
        transport = Mock(route='scrapling')
        transport._honor_retry_after.return_value = None
        client = WalmartLabClient(transport, 'backup')
        data = payload(True)
        body = '<script id="__NEXT_DATA__" type="application/json">' + __import__('json').dumps(data) + '</script>'
        client.fetch_zenrows_json_response = Mock(return_value=(
            {'status': 200, 'blocked': False, 'source': 'zenrows_json'},
            {'html': body, 'xhr': [{'url': 'ItemByIdBtf', 'body': __import__('json').dumps(data)}]}))
        result = client.fetch_similar_product_names(URL, current_item='123')
        self.assertEqual(result['names'], 'Original recommendation TV')
        client.fetch_zenrows_json_response.assert_called_once()
        transport.request_primary.assert_not_called()


if __name__ == '__main__':
    unittest.main()
