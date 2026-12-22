import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from walmart.tv.lab_transport import LabTransport
from walmart.tv.verification_page import is_verification_page


PRODUCT = 'https://www.walmart.com/ip/TV/123'
BLOCKED = 'https://www.walmart.com/blocked?token=private'
VERIFICATION = '<title>Robot or human?</title><div id="px-captcha"><iframe></iframe></div>'
def product_html(model='F123', price='$199.00'):
    initial = {'product': {'usItemId': '123', 'name': '65-inch TV',
                           'priceInfo': {'currentPrice': {'priceString': price}}},
               'idml': {'specifications': [{'name': 'Model', 'value': model}]}}
    data = {'query': {'id': '123'}, 'props': {'pageProps': {'initialData': initial}}}
    return '<script id="__NEXT_DATA__">' + json.dumps(data) + '</script>'


PRODUCT_HTML = product_html()


class VerificationPageTest(unittest.TestCase):
    def test_classifies_widget_separately_from_product_copy_and_other_errors(self):
        product_mentions_prompt = (
            '<title>Press &amp; Hold TV remote</title>'
            '<script>const template = \'<div id="px-captcha">Robot or human?</div>\';</script>'
            + PRODUCT_HTML
        )
        self.assertTrue(is_verification_page(VERIFICATION, BLOCKED))
        self.assertTrue(is_verification_page(VERIFICATION, PRODUCT))
        self.assertTrue(is_verification_page(
            '<main id="px-captcha">Press &amp; Hold</main>', BLOCKED))
        self.assertFalse(is_verification_page(product_mentions_prompt, PRODUCT))
        self.assertFalse(is_verification_page('<title>Access Denied</title>', BLOCKED))
        self.assertFalse(is_verification_page('<h1>Press &amp; Hold</h1>', PRODUCT))

    def test_pauses_then_passes_recovered_page_through_existing_validator(self):
        with tempfile.TemporaryDirectory() as directory:
            client, session = self.make_transport(directory, manual=True)
            client._snapshot = Mock(return_value=(None, PRODUCT, PRODUCT_HTML))
            accept = Mock(return_value=True)
            result = client.request_primary(PRODUCT, accept, max_attempts=1)

            self.assertEqual(result['data']['query']['id'], '123')
            self.assertEqual(result['attempts'][0]['verification_outcome'], 'cleared')
            accept.assert_called_once_with(result['data'], PRODUCT)
            client._fetch.assert_called_once_with(PRODUCT)
            client._snapshot.assert_called_once()
            session.verification_screenshot.assert_called_once()
            events = self.events(client)
            found = next(event for event in events if event['event'] == 'verification_detected')
            capture = next(event for event in events if event['event'] == 'verification_capture')
            self.assertEqual(found['requested_url'], PRODUCT)
            self.assertEqual(found['verification_url'], BLOCKED.split('?')[0])
            self.assertTrue(found['detected_at_utc'].endswith('+00:00'))
            self.assertTrue((Path(directory) / capture['screenshot']).is_file())

    def test_headless_and_timeout_are_separate_from_product_request_failure(self):
        for manual, expected in ((False, 'manual_unavailable'), (True, 'timed_out')):
            with self.subTest(manual=manual), tempfile.TemporaryDirectory() as directory:
                client, _ = self.make_transport(directory, manual=manual)
                accept = Mock(return_value=True)
                with patch('walmart.tv.lab_transport.MANUAL_VERIFICATION_TIMEOUT', 0):
                    result = client.request_primary(PRODUCT, accept, max_attempts=1)
                self.assertIsNone(result['data'])
                self.assertEqual(result['attempts'][0]['failure_kind'], 'verification')
                self.assertEqual(result['attempts'][0]['verification_outcome'], expected)
                accept.assert_not_called()
                client._fetch.return_value = (None, PRODUCT, '<title>Empty product</title>')
                client.request_primary(PRODUCT, accept, max_attempts=1)
                self.assertEqual(dict(client.request_counts), {
                    'verification_detected': 1, 'verification_failed': 1,
                    'product_request_attempt_failed': 1})

    def test_screenshot_failure_does_not_prevent_manual_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            client, session = self.make_transport(directory, manual=True)
            session.verification_screenshot.side_effect = None
            session.verification_screenshot.return_value = 'verification_page_changed'
            client._snapshot = Mock(return_value=(None, PRODUCT, PRODUCT_HTML))
            response = client.request_primary(PRODUCT, lambda *_: True, max_attempts=1)
            self.assertTrue(response['data'])
            capture = next(event for event in self.events(client) if event['event'] == 'verification_capture')
            self.assertEqual(capture['screenshot_error'], 'verification_page_changed')

    def test_screen_disappearance_without_the_expected_sku_and_price_is_not_recovery(self):
        for html, reason in ((product_html('WRONG'), 'sku_mismatch'),
                             (product_html(price=''), 'current_price_missing')):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                client, _ = self.make_transport(directory, manual=True)
                client._snapshot = Mock(return_value=(None, PRODUCT, html))
                with patch('walmart.tv.lab_transport.MANUAL_VERIFICATION_TIMEOUT', 0.1):
                    result = client.request_primary(
                        PRODUCT, lambda *_: True, max_attempts=1, expected_recovery_sku='F123')
                self.assertIsNone(result['data'])
                self.assertEqual(result['attempts'][0]['verification_outcome'], 'product_not_verified')
                self.assertNotIn('verification_cleared', client.request_counts)
                finished = next(event for event in self.events(client) if event['event'] == 'verification_finished')
                self.assertEqual(finished['validation_error'], reason)

    @staticmethod
    def make_transport(directory, *, manual):
        client = LabTransport('seleniumbase_chrome', backup_only=True)
        client.event_path = Path(directory) / 'transport_events.jsonl'
        client.evidence_dir = Path(directory)
        client.manual_verification = manual
        client._pace = Mock()
        client._ensure_browser = Mock()
        client._fetch = Mock(return_value=(None, BLOCKED, VERIFICATION))
        session = Mock()

        def take_screenshot(url, path):
            path.write_bytes(b'test output')

        session.verification_screenshot.side_effect = take_screenshot
        client._selenium_state = {'client': session}
        return client, session

    @staticmethod
    def events(client):
        return [json.loads(line) for line in client.event_path.read_text(encoding='utf-8').splitlines()]
