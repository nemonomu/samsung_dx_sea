import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from walmart.tv.lab_next_data import WalmartLabClient
from walmart.tv.lab_transport import LabTransport, sanitize_evidence


class LabClientTests(unittest.TestCase):
    def test_detail_uses_existing_caller_identity_rule(self):
        transport = Mock(route='scrapling', current_route='scrapling')
        transport.request_primary.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'primary')
        client._usable_detail_or_review = Mock(return_value=True)
        url = 'https://www.walmart.com/ip/123'
        client.fetch_next_data(url, accept_response=lambda data: True)
        accept = transport.request_primary.call_args.args[1]
        data = {'props': {'pageProps': {'initialData': {'data': {'product': {'id': '123'}}}}}}
        self.assertTrue(accept(data, url))
        data['props']['pageProps']['initialData']['data']['product']['id'] = '456'
        self.assertTrue(accept(data, 'https://www.walmart.com/ip/456'))
        client.fetch_next_data(url, accept_response=lambda data: False)
        self.assertFalse(transport.request_primary.call_args.args[1](data, 'https://www.walmart.com/ip/456'))

    def test_direct_review_quality_check_does_not_reject_browser_response(self):
        transport = Mock(route='scrapling', current_route='scrapling')
        transport.request_primary.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'primary')
        client._usable_detail_or_review = Mock(return_value=True)
        client.fetch_next_data('https://www.walmart.com/reviews/product/123',
                               accept_direct_review=lambda data: False)
        accept = transport.request_primary.call_args.args[1]
        self.assertFalse(accept({}, 'https://www.walmart.com/reviews/product/123'))
        transport.current_route = 'seleniumbase_chrome'
        self.assertTrue(accept({}, 'https://www.walmart.com/reviews/product/123'))

    def test_primary_and_backup_are_separate(self):
        transport = Mock()
        transport.request_primary.return_value = {
            'data': None, 'html': '', 'attempts': [{'route': 'scrapling', 'status': 503}],
        }
        client = WalmartLabClient(transport, 'primary')
        result = client.fetch_next_data('https://www.walmart.com/search?q=tv&page=1')
        self.assertIsNone(result['next_data'])
        transport.request_primary.assert_called_once()
        transport.request_backup.assert_not_called()
        self.assertIn('https://www.walmart.com/search?q=tv&page=1', client.failed_urls)

    def test_no_zenrows_similar_during_first_pass(self):
        transport = Mock()
        transport.capture_similar.return_value = {'names': None, 'status': 'unverified', 'meta': {}}
        transport.request_primary.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'primary')
        client.fetch_zenrows_json_response = Mock(side_effect=AssertionError('unexpected paid request'))
        response = client.fetch_similar_product_names('https://www.walmart.com/ip/123', current_item='123')
        self.assertIsNone(response['names'])
        self.assertTrue(client.similar_deferred)
        client.fetch_zenrows_json_response.assert_not_called()

    def test_outer_review_retry_cannot_repeat_exhausted_primary_requests(self):
        transport = Mock()
        transport.route = 'scrapling'
        transport.request_primary.return_value = {
            'data': None, 'html': '', 'attempts': [{'status': 503}] * 3,
        }
        client = WalmartLabClient(transport, 'primary')
        url = 'https://www.walmart.com/reviews/product/123?page=2'
        client.fetch_next_data(url)
        result = client.fetch_next_data(url)
        self.assertEqual(transport.request_primary.call_count, 1)
        self.assertEqual(result['attempts'][0]['error'], 'primary_attempt_budget_exhausted')

    def test_product_identity_mismatch_rejected(self):
        transport = Mock()
        transport.request_primary.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'primary')
        client.fetch_next_data('https://www.walmart.com/ip/123')
        accept = transport.request_primary.call_args.args[1]
        client._usable_detail_or_review = Mock(return_value=True)
        wrong = {'props': {'pageProps': {'initialData': {'data': {'product': {'usItemId': '456'}}}}}}
        self.assertFalse(accept(wrong, 'https://www.walmart.com/ip/123'))

    def test_foreign_final_host_or_changed_option_rejected(self):
        transport = Mock()
        transport.request_primary.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'primary')
        url = 'https://www.walmart.com/ip/123?classType=VARIANT'
        client.fetch_next_data(url)
        accept = transport.request_primary.call_args.args[1]
        client._usable_detail_or_review = Mock(return_value=True)
        data = {'query': {'classType': 'VARIANT'}, 'props': {'pageProps': {'initialData': {'data': {'product': {'usItemId': '123'}}}}}}
        self.assertFalse(accept(data, 'https://example.com/ip/123?classType=VARIANT'))
        self.assertFalse(accept(data, 'https://www.walmart.com/ip/123?classType=REGULAR'))
        data['query']['classType'] = 'REGULAR'
        self.assertFalse(accept(data, url))

    def test_429_records_deadline_before_backup_handoff(self):
        client = LabTransport.__new__(LabTransport)
        client.route = 'scrapling'
        client._pace = Mock()
        client._clock = Mock()
        client._fetch = Mock(return_value=(429, 'https://www.walmart.com/ip/123', '', '90'))
        result = client.request_primary('https://www.walmart.com/ip/123', lambda data, final: True)
        self.assertIsNone(result['data'])
        self.assertEqual(client._fetch.call_count, 1)
        self.assertEqual(result['attempts'][0]['retry_after_seconds'], 90)
        self.assertIn('not_before', client._clock.call_args.kwargs)

    def test_zenrows_html_and_json_pass_retry_after_to_caller(self):
        from walmart.tv.wmart_tv_next_data import WalmartNextDataClient
        client = WalmartNextDataClient()
        client.zenrows_api_key = 'test-only'
        response = Mock(status_code=429, text='', url='https://example.test/',
                        headers={'Retry-After': '90'})
        response.json.return_value = {}
        with patch('walmart.tv.wmart_tv_next_data.requests.get', return_value=response):
            for fetch in (client.fetch_zenrows_html, client.fetch_zenrows_json_response):
                meta, _ = fetch('https://www.walmart.com/ip/123')
                self.assertEqual(meta['status'], 429)
                self.assertEqual(meta['retry_after'], '90')

    def test_backup_detail_must_match_observed_listing_location(self):
        transport = Mock()
        transport.request_backup.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'backup', expected_zip='95829')
        url = 'https://www.walmart.com/ip/123'
        client.fetch_next_data(url)
        accept = transport.request_backup.call_args.args[1]
        client._usable_detail_or_review = Mock(return_value=True)
        data = {'props': {'pageProps': {'initialData': {'data': {'product': {'usItemId': '123'}}}}}}
        with patch('walmart.tv.lab_next_data.response_zip', return_value='10001'):
            self.assertFalse(accept(data, None))
        with patch('walmart.tv.lab_next_data.response_zip', return_value=None):
            self.assertFalse(accept(data, None))
        with patch('walmart.tv.lab_next_data.response_zip', return_value='95829'):
            self.assertTrue(accept(data, None))

    def test_backup_detail_without_listing_zip_remains_unverified(self):
        transport = Mock()
        transport.request_backup.return_value = {'data': None, 'html': '', 'attempts': []}
        client = WalmartLabClient(transport, 'backup', expected_zip=None)
        url = 'https://www.walmart.com/ip/123'
        client.fetch_next_data(url)
        accept = transport.request_backup.call_args.args[1]
        client._usable_detail_or_review = Mock(return_value=True)
        data = {'props': {'pageProps': {'initialData': {'data': {'product': {'usItemId': '123'}}}}}}
        with patch('walmart.tv.lab_next_data.response_zip', return_value='95829'):
            self.assertFalse(accept(data, None))

    def test_evidence_removes_credentials_and_personal_fields(self):
        value = {'product': {'usItemId': '123', 'name': 'TV', 'email': 'private@example.com'},
                 'sessionToken': 'secret-token', 'headers': {'Cookie': 'secret-cookie'},
                 'nested': [{'name': 'access_token', 'value': 'secret-value'}],
                 'url': 'https://example.test/path?apikey=secret-key&x=1'}
        cleaned = sanitize_evidence(value)
        text = str(cleaned)
        self.assertNotIn('secret-token', text)
        self.assertNotIn('secret-cookie', text)
        self.assertNotIn('secret-value', text)
        self.assertNotIn('secret-key', text)
        self.assertNotIn('private@example.com', text)
        self.assertEqual(cleaned['product']['usItemId'], '123')
        self.assertEqual(cleaned['product']['name'], 'TV')

    def test_derived_evidence_omits_unrelated_personal_data(self):
        client = LabTransport.__new__(LabTransport)
        data = {'query': {'classType': 'REGULAR'}, 'props': {'pageProps': {'initialData': {'data': {
            'product': {'usItemId': '123', 'name': 'Example TV', 'priceInfo': {'currentPrice': {'priceString': '$10.00'}}},
            'customer': {'unknownField': 'private-person-example'}, 'accessToken': 'secret-token'}}}}}
        html = '<title>TV</title><script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + '</script>'
        with tempfile.TemporaryDirectory() as tmp:
            client.evidence_dir = Path(tmp)
            name = client._evidence('https://www.walmart.com/ip/123?classType=REGULAR', 'scrapling', html, 200)
            saved = (Path(tmp) / name).read_text(encoding='utf-8')
            self.assertNotIn('secret-token', saved)
            self.assertNotIn('private-person-example', saved)
            payload = json.loads(saved)
            self.assertEqual(payload['format'], 'redacted_derived_evidence')
            self.assertEqual(payload['fields']['item'], '123')


if __name__ == '__main__':
    unittest.main()
