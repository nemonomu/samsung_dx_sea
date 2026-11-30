"""Recommendation capture uses the active page without altering the detail body."""
import unittest
from unittest.mock import Mock, patch

from walmart.tv.lab_transport import LabTransport
from walmart.tv.lab_chain import ChainedTransport

URL = 'https://www.walmart.com/ip/123?classType=VARIANT'


class SimilarCaptureTests(unittest.TestCase):
    def setUp(self):
        self.transport = LabTransport.__new__(LabTransport)
        self.transport.route = 'seleniumbase_chrome'
        self.transport._selenium_state = {'client': object(), 'requested_url': URL}
        self.transport._pace = Mock()
        self.transport._ensure_browser = Mock()
        self.transport._event = Mock()
        self.transport._fetch = Mock(return_value=(None, URL, 'first'))
        self.transport._snapshot = Mock(return_value=(None, URL, 'later'))
        patches = [
            patch('walmart.tv.lab_transport.extract_next_data',
                  side_effect=lambda body: {'query': {'classType': 'VARIANT'}, 'body': body}),
            patch('walmart.tv.lab_transport.get_initial_data', return_value={'product': {'usItemId': '123'}}),
            patch('walmart.tv.lab_transport.response_zip', return_value='95829'),
            patch('walmart.tv.lab_transport.is_blocked_html', return_value=False),
            patch('walmart.tv.lab_transport.WalmartNextDataClient._usable_detail_or_review', return_value=True),
            patch('walmart.tv.lab_transport.parse_similar_product_names_from_html',
                  side_effect=lambda body: 'related HTML' if body == 'later' else None),
            patch('walmart.tv.lab_transport.parse_similar_product_names', return_value=None),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    @patch('walmart.tv.lab_transport.time.sleep')
    def test_reuses_original_detail_and_polls_without_navigation(self, sleep):
        result = self.transport.capture_similar(URL, '123', expected_zip='95829', reuse=True,
                                                initial_html='first', initial_final_url=URL)
        self.assertEqual(result['names'], 'related HTML')
        self.assertTrue(result['meta']['same_session'])
        self.transport._fetch.assert_not_called()
        self.transport._pace.assert_not_called()
        self.transport._snapshot.assert_called_once()

    def test_separate_browser_visit_requires_proven_same_location(self):
        result = self.transport.capture_similar(URL, '123', expected_zip=None, reuse=False)
        self.assertEqual(result['meta']['reason'], 'location_mismatch_or_unverified')
        self.transport._pace.assert_called_once()
        self.transport._fetch.assert_called_once_with(URL)
        self.assertEqual([call.args[1] for call in self.transport._event.call_args_list],
                         ['request_started', 'request_finished'])
        start, end = (call.args[2] for call in self.transport._event.call_args_list)
        self.assertTrue(start['started_at_utc'])
        self.assertEqual(start['started_at_utc'], end['started_at_utc'])

    def test_reused_browser_refuses_a_different_page(self):
        self.transport._selenium_state['requested_url'] = URL + '&page=2'
        result = self.transport.capture_similar(URL, '123', reuse=True)
        self.assertEqual(result['meta']['reason'], 'same_page_unavailable')
        self.transport._snapshot.assert_not_called()

    def test_changed_option_is_never_used(self):
        self.transport._fetch.return_value = (None, URL.replace('VARIANT', 'REGULAR'), 'later')
        result = self.transport.capture_similar(URL, '123', expected_zip='95829')
        self.assertEqual(result['meta']['reason'], 'page_identity_or_option_mismatch')
        self.assertIsNone(result['names'])

    @patch('walmart.tv.lab_transport.get_initial_data', return_value={'product': {'id': '123'}})
    def test_product_id_only_is_unverified_as_in_original_browser(self, initial):
        result = self.transport.capture_similar(URL, '123', expected_zip='95829', reuse=True,
                                                initial_html='later', initial_final_url=URL)
        self.assertIsNone(result['names'])
        self.assertEqual(result['meta']['reason'], 'page_identity_or_option_mismatch')
        self.transport._fetch.assert_not_called()

    def test_chain_uses_same_session_client(self):
        chain = ChainedTransport.__new__(ChainedTransport)
        import threading
        chain._request_lock = threading.RLock()
        chain.backup_only = False
        chain.event_path = chain.evidence_dir = None
        browser = Mock()
        browser.capture_similar.return_value = {'names': 'related', 'status': 'ok', 'meta': {}}
        chain.clients = {'seleniumbase_chrome': browser}
        result = chain.capture_similar(URL, '123', expected_zip='95829', reuse=True,
                                       initial_html='first', initial_final_url=URL)
        self.assertEqual(result['names'], 'related')
        browser.capture_similar.assert_called_once_with(
            URL, '123', expected_zip='95829', reuse=True, initial_html='first',
            initial_final_url=URL, wait_seconds=7)

    def test_other_process_request_during_browser_start_is_respected(self):
        # A second collector starts at t=19 while this browser is still starting.
        clock = {'now': 0, 'last': 0, 'navigation': None}
        def browser_start():
            clock['now'], clock['last'] = 20, 19
        def pace():
            clock['now'] = max(clock['now'], clock['last'] + 10.1)
            clock['last'] = clock['now']
        def fetch(_url):
            clock['navigation'] = clock['now']
            return None, URL, 'later'
        self.transport._ensure_browser.side_effect = browser_start
        self.transport._pace.side_effect = pace
        self.transport._fetch.side_effect = fetch
        result = self.transport.capture_similar(URL, '123', expected_zip='95829')
        self.assertEqual(result['names'], 'related HTML')
        self.assertAlmostEqual(clock['navigation'] - 19, 10.1)

    @patch('walmart.tv.lab_transport.LabTransport._evidence', return_value=None)
    def test_primary_also_paces_after_browser_start(self, evidence):
        clock = {'now': 0, 'last': 0, 'navigation': None}
        def browser_start():
            clock['now'], clock['last'] = 20, 19
        def pace():
            clock['now'] = max(clock['now'], clock['last'] + 10.1)
            clock['last'] = clock['now']
        def fetch(_url):
            clock['navigation'] = clock['now']
            return None, URL, 'later'
        self.transport._ensure_browser.side_effect = browser_start
        self.transport._pace.side_effect = pace
        self.transport._fetch.side_effect = fetch
        self.transport._honor_retry_after = Mock(return_value=None)
        result = self.transport.request_primary(URL, lambda data, final: True, max_attempts=1)
        self.assertIsNotNone(result['data'])
        self.assertAlmostEqual(clock['navigation'] - 19, 10.1)

    def test_failed_browser_start_does_not_claim_a_site_request(self):
        self.transport._ensure_browser.side_effect = RuntimeError('cannot start')
        result = self.transport.request_primary(URL, lambda data, final: True, max_attempts=1)
        self.assertIsNone(result['data'])
        self.assertEqual(result['attempts'][0]['stage'], 'browser_startup')
        self.transport._pace.assert_not_called()
        self.transport._fetch.assert_not_called()
        self.assertEqual([call.args[1] for call in self.transport._event.call_args_list], ['route_failed'])
