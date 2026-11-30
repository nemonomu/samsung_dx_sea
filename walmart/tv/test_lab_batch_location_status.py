import json
import socket
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import config
    _stub_config = False
except ModuleNotFoundError as exc:
    if exc.name != 'config':
        raise
    sys.modules['config'] = types.SimpleNamespace(DB_CONFIG={}, EMAIL_CONFIG={})
    _stub_config = True
try:
    from walmart.tv import lab_batch, lab_staged_details, wmart_tv_crawl
finally:
    if _stub_config:
        del sys.modules['config']


class BatchLocationStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target in ('socket.socket.connect', 'socket.socket.connect_ex', 'socket.create_connection',
                       'socket.getaddrinfo', 'requests.sessions.Session.request', 'psycopg2.connect',
                       'smtplib.SMTP', 'smtplib.SMTP_SSL'):
            stack.enter_context(patch(target, side_effect=AssertionError('network, database, and SMTP disabled')))

    def run_batch(self, recovery):
        class Listing:
            def __init__(self, kind, **kwargs):
                self.page_type = kind
                self.max_products = 1
                self.db_conn = Mock()
                self.db_conn.closed = False
            def initialize(self): return True
            def build_db_item_cache(self, table): return {}

        class Pass:
            def __init__(self, crawler, path):
                self.crawler = crawler
                self.confirmed_end = 1
                self.saved_total = 1
                self.applied = {1}
                self.pages = {1: {'status': 'ok', 'records': []}}
                if crawler.page_type == 'main' and recovery is not None:
                    self.pages[1].update(previous_failure={'status': 'failed'}, location_verified=recovery)
            def collect_primary(self): pass
            def apply_contiguous(self): pass
            def recover_missing(self): pass

        class Detail:
            def __init__(self, **kwargs):
                self.detail_report = {'target_records': 1, 'detail_records': 1}
            def run(self): return True

        integrated = Mock()
        integrated.batch_id = 'w_test'
        integrated._lab_transport = Mock(route='scrapling')
        integrated._lab_output_directory = self.root
        integrated._lab_previous_status = None
        integrated._lab_smoke = False
        integrated._lab_chain = True
        integrated._lab_runtime = {}
        integrated._lab_zenrows_only = False
        with patch.object(lab_batch, 'WalmartTVMainCrawler', side_effect=lambda **kw: Listing('main', **kw)), \
             patch.object(lab_batch, 'WalmartTVBSRCrawler', side_effect=lambda **kw: Listing('bsr', **kw)), \
             patch.object(lab_batch, 'ListingPass', Pass), \
             patch.object(lab_batch, 'WalmartTVDetailCrawler', Detail), \
             patch.object(lab_batch, 'pending_details', side_effect=[1, 0, 0]), \
             patch.object(lab_staged_details, 'unranked_candidates', return_value=[]), \
             patch.object(lab_staged_details, 'collect_staged', return_value={}), \
             patch.object(wmart_tv_crawl, 'send_walmart_tv_email_report') as email:
            result = lab_batch.run_lab_batch(integrated)
        return result, json.loads((self.root / 'status.json').read_text(encoding='utf-8')), email.call_args.args

    def test_complete_primary_has_no_location_warning(self):
        result, status, email = self.run_batch(None)
        self.assertTrue(result)
        self.assertEqual(status['state'], 'complete')
        self.assertFalse(email[0].startswith('WARNING '))

    def test_recovered_page_remains_partial_for_unknown_zip_or_session(self):
        for location_verified in (False, True):
            with self.subTest(location_verified=location_verified):
                result, status, email = self.run_batch(location_verified)
                self.assertFalse(result)
                self.assertEqual(status['state'], 'partial')
                self.assertEqual(status['stages']['main']['saved'], status['stages']['main']['target'])
                self.assertEqual(status['stages']['main']['boundary_session_unverified_pages'], [1])
                self.assertEqual(status['stages']['main']['location_unverified_pages'], [] if location_verified else [1])
                self.assertTrue(email[0].startswith('WARNING '))
                self.assertIn('state: partial', email[1])


if __name__ == '__main__':
    unittest.main()
