import unittest
from unittest.mock import patch
from walmart.tv.lab_chain import ChainedTransport


class FakeTransport:
    outcome = {}
    calls = []
    def __init__(self, route, backup_only=False):
        self.route, self.backup_only = route, backup_only
    def request_primary(self, url, accept, max_attempts=3):
        self.calls.append(self.route)
        if max_attempts != 1:
            raise AssertionError('each route gets only one attempt')
        valid = self.outcome.get(self.route, False)
        return {'data': {'valid': True} if valid else None, 'html': '', 'final_url': url if valid else None,
                'attempts': [{'route': self.route, 'valid': valid}]}
    def request_backup(self, url, accept):
        self.calls.append('zenrows')
        return {'data': {'valid': True}, 'attempts': [{'route': 'zenrows_static', 'valid': True}]}
    def _event(self, *args, **kwargs):
        return getattr(self, 'event_path', None)
    def close(self):
        pass


class ChainTests(unittest.TestCase):
    def setUp(self):
        FakeTransport.calls = []
        FakeTransport.outcome = {}

    @patch('walmart.tv.lab_chain.LabTransport', FakeTransport)
    def test_similar_backup_can_log_before_any_html_backup(self):
        chain = ChainedTransport()
        chain.event_path = 'transport_events.jsonl'
        chain.evidence_dir = 'evidence'
        self.assertEqual(chain._event('https://www.walmart.com/ip/1', 'request_started',
                                      {'route': 'zenrows_json'}), chain.event_path)
        self.assertEqual(chain.control.evidence_dir, chain.evidence_dir)

    @patch('walmart.tv.lab_chain.LabTransport', FakeTransport)
    def test_stops_after_first_success(self):
        FakeTransport.outcome = {'curl_cffi_chrome': True}
        chain = ChainedTransport()
        result = chain.request_primary('https://www.walmart.com/ip/1', lambda *_: True)
        self.assertEqual(FakeTransport.calls, ['scrapling', 'curl_cffi_chrome'])
        self.assertEqual([a['route'] for a in result['attempts']], FakeTransport.calls)
        chain.close()

    @patch('walmart.tv.lab_chain.LabTransport', FakeTransport)
    def test_three_failures_are_handed_to_zenrows(self):
        chain = ChainedTransport()
        result = chain.request_primary('https://www.walmart.com/ip/1', lambda *_: True)
        self.assertIsNone(result['data'])
        result = chain.request_backup('https://www.walmart.com/ip/1', lambda *_: True)
        self.assertTrue(result['data'])
        self.assertEqual(FakeTransport.calls, ['scrapling', 'curl_cffi_chrome', 'seleniumbase_chrome', 'zenrows'])
        chain.close()

    @patch('walmart.tv.lab_chain.LabTransport', FakeTransport)
    def test_backup_only_does_not_start_primary(self):
        chain = ChainedTransport(backup_only=True)
        with self.assertRaises(RuntimeError):
            chain.request_primary('https://www.walmart.com/ip/1', lambda *_: True)
        chain.request_backup('https://www.walmart.com/ip/1', lambda *_: True)
        self.assertEqual(FakeTransport.calls, ['zenrows'])
        chain.close()

    @patch('walmart.tv.lab_chain.LabTransport', FakeTransport)
    def test_total_primary_budget_limits_routes(self):
        chain = ChainedTransport()
        result = chain.request_primary('https://www.walmart.com/ip/1', lambda *_: True, max_attempts=2)
        self.assertIsNone(result['data'])
        self.assertEqual(FakeTransport.calls, ['scrapling', 'curl_cffi_chrome'])
        self.assertEqual(len(result['attempts']), 2)
        chain.close()
