import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

if 'config' not in sys.modules:
    config = ModuleType('config')
    config.DB_CONFIG = {}
    config.EMAIL_CONFIG = {}
    sys.modules['config'] = config

from walmart.tv import wmart_tv_launcher as launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(launcher, 'STATE_ROOT', self.root))
        self.stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network disabled')))
        self.stack.enter_context(patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('network disabled')))
        self.stack.enter_context(patch('socket.create_connection', side_effect=AssertionError('network disabled')))
        self.stack.enter_context(patch('socket.getaddrinfo', side_effect=AssertionError('network disabled')))
        self.stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network disabled')))
        self.stack.enter_context(patch('psycopg2.connect', side_effect=AssertionError('database disabled')))
        self.stack.enter_context(patch('walmart.tv.walmart_tv_telegram.send', return_value='mock'))
        self.stack.enter_context(patch('smtplib.SMTP', side_effect=AssertionError('SMTP disabled')))
        self.stack.enter_context(patch('smtplib.SMTP_SSL', side_effect=AssertionError('SMTP disabled')))

    def saved(self, batch='w20261130_120000'):
        state = {'batch_id': batch, 'state': 'partial', 'sentinel': {'existing': 'preserve'}}
        output = self.root / batch
        output.mkdir()
        (output / 'status.json').write_text(json.dumps(state), encoding='utf-8')
        return state

    def invoke(self, argv, *, outcome=True):
        from walmart.tv import lab_batch, lab_chain
        crawler = Mock()
        crawler.account_name = 'Walmart'
        crawler.batch_id = None
        crawler.base_crawler.generate_batch_id.return_value = 'w20261130_130000'
        real_transport = lab_chain.ChainedTransport
        route_instances = []

        class FakeRoute:
            def __init__(self, route, backup_only=False):
                self.route, self.backup_only = route, backup_only
                self.closed = False
                route_instances.append(self)
            def close(self):
                self.closed = True

        captured = {}
        def run(actual):
            captured['crawler'] = actual
            captured['transport'] = actual._lab_transport
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        def create(batch_id=None):
            crawler.batch_id = batch_id
            return crawler
        with patch.object(launcher, 'WalmartTVIntegratedCrawler', side_effect=create) as ctor, \
             patch.object(lab_chain, 'LabTransport', FakeRoute), \
             patch.object(lab_batch, 'run_lab_batch', side_effect=run):
            result = launcher.main(argv)
        self.assertIsInstance(captured['transport'], real_transport)
        self.assertTrue(all(route.closed for route in route_instances))
        return result, crawler, ctor, captured

    def test_explicit_resume_zenrows_uses_same_checkpoint_and_backup_only(self):
        previous = self.saved()
        result, crawler, ctor, captured = self.invoke(['--zenrows-recovery', '--resume', previous['batch_id']])
        self.assertEqual(result, 0)
        ctor.assert_called_once_with(batch_id=previous['batch_id'])
        self.assertEqual(crawler._lab_previous_status, previous)
        self.assertTrue(crawler._lab_zenrows_only)
        self.assertTrue(captured['transport'].backup_only)
        self.assertEqual(crawler._lab_output_directory, self.root / previous['batch_id'])
        self.assertEqual(json.loads((crawler._lab_output_directory / 'status.json').read_text()), previous)

    def test_exception_closes_transport(self):
        from walmart.tv import lab_batch, lab_chain
        self.saved()
        route = Mock()
        with patch.object(launcher, 'WalmartTVIntegratedCrawler') as factory, \
             patch.object(lab_chain, 'LabTransport', return_value=route), \
             patch.object(lab_batch, 'run_lab_batch', side_effect=RuntimeError('test')):
            factory.return_value.batch_id = 'w20261130_120000'
            with self.assertRaisesRegex(RuntimeError, 'test'):
                launcher.main(['--resume', 'w20261130_120000'])
        route.close.assert_called_once()

    def test_latest_uses_existing_checkpoint(self):
        old = self.saved('w20261129_100000')
        new = self.saved('w20261130_100000')
        os.utime(self.root / old['batch_id'] / 'status.json', (10, 10))
        os.utime(self.root / new['batch_id'] / 'status.json', (20, 20))
        result, crawler, ctor, captured = self.invoke(['--resume-latest'])
        self.assertEqual(result, 0)
        ctor.assert_called_once_with(batch_id=new['batch_id'])
        self.assertEqual(crawler._lab_previous_status, new)
        self.assertFalse(crawler._lab_zenrows_only)

    def test_real_batch_flow_keeps_previous_state_and_closes_connections(self):
        from walmart.tv import lab_batch, lab_chain, lab_staged_details, lab_saved_full, lab_saved_partial
        previous = self.saved()
        events, connections = [], []

        class FakeConnection:
            closed = False
            def __init__(self):
                self.cursor_obj = Mock()
                self.cursor_obj.fetchall.return_value = []
                connections.append(self)
            def cursor(self):
                return self.cursor_obj
            def close(self):
                self.closed = True

        class FakeListing:
            def __init__(self, test_mode, batch_id, kind):
                self.page_type, self.batch_id = kind, batch_id
                self.max_products = 1
                self.db_conn = FakeConnection()
                self.db_item_map = {}
            def initialize(self):
                return True
            def build_db_item_cache(self, table):
                return {}

        class FakePass:
            def __init__(self, crawler, state_path):
                self.crawler = crawler
                self.pages = {1: {'status': 'ok', 'records': []}}
                self.applied = {1}
                self.saved_total = 1
                self.confirmed_end = 1
            def collect_primary(self): events.append(self.crawler.page_type + '_primary')
            def apply_contiguous(self): events.append(self.crawler.page_type + '_save')
            def recover_missing(self): events.append(self.crawler.page_type + '_recovery')

        class FakeDetail:
            def __init__(self, **kwargs):
                self.detail_report = {'target_records': 1, 'detail_records': 1}
            def run(self):
                events.append('detail_primary_and_recovery')
                return True

        class FakeRoute:
            def __init__(self, route, backup_only=False): self.route = route
            def close(self): events.append('transport_closed')

        crawler = Mock()
        crawler.batch_id = previous['batch_id']
        crawler.base_crawler.start_logging.return_value = str(self.root / 'launcher.log')
        with patch.object(launcher, 'WalmartTVIntegratedCrawler', return_value=crawler), \
             patch.object(lab_chain, 'LabTransport', FakeRoute), \
             patch.object(lab_batch, 'WalmartTVMainCrawler', side_effect=lambda **kw: FakeListing(kind='main', **kw)), \
             patch.object(lab_batch, 'WalmartTVBSRCrawler', side_effect=lambda **kw: FakeListing(kind='bsr', **kw)), \
             patch.object(lab_batch, 'WalmartTVDetailCrawler', FakeDetail), \
             patch.object(lab_batch, 'ListingPass', FakePass), \
             patch.object(lab_batch, 'pending_details', side_effect=[1, 0, 0]), \
             patch.object(lab_staged_details, 'unranked_candidates', return_value=[]), \
             patch.object(lab_staged_details, 'collect_staged', return_value={}), \
             patch.object(lab_saved_full, 'recover_saved_full', return_value=[]), \
             patch.object(lab_saved_partial, 'recover_saved_partials', return_value=[]):
            self.assertEqual(launcher.main(['--resume', previous['batch_id']]), 0)
        status = json.loads((self.root / previous['batch_id'] / 'status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['sentinel'], previous['sentinel'])
        self.assertEqual(status['state'], 'complete')
        self.assertLess(events.index('main_primary'), events.index('detail_primary_and_recovery'))
        self.assertLess(events.index('bsr_primary'), events.index('detail_primary_and_recovery'))
        self.assertLess(events.index('detail_primary_and_recovery'), events.index('main_recovery'))
        self.assertTrue(all(connection.closed for connection in connections))
        self.assertEqual(events[-1], 'transport_closed')

    def replay_scenario(self, kind, succeeds, failure=False):
        from walmart.tv import (lab_batch, lab_chain, lab_staged_details, lab_saved_full,
                                lab_saved_partial, wmart_tv_crawl, wmart_tv_dt, wmart_tv_save_recovery)
        batch = 'w20261130_120000'
        url = 'https://www.walmart.com/ip/123'
        previous = self.saved(batch)
        previous['detail_runs'] = [
            {'stage': 'primary_details', 'ok': True,
             'report': {'target_records': 776655, 'detail_records': 776655}},
            {'stage': 'newly_recovered_list_details', 'ok': False,
             'report': {'target_records': 1, 'detail_records': 0, 'all_targets_processed': True,
                        'run_errors': [{'stage': 'detail_save_rejected', 'url': url}]}}
        ]
        (self.root / batch / 'status.json').write_text(json.dumps(previous), encoding='utf-8')
        directory = self.root / batch / 'save_recovery'
        directory.mkdir()
        row = {'product_url': url, 'item': '123', '_save_crawl_datetime': '2026-11-30T00:00:00'}
        identity = type('Identity', (), {'test_mode': False, 'account_name': 'Walmart', 'batch_id': batch})()
        key = wmart_tv_save_recovery.recovery_key(identity, row, kind)
        snapshot = directory / (key + '.pending.json')
        snapshot.write_text(json.dumps({'version': 1, 'account_name': 'Walmart', 'batch_id': batch,
                                        'test_mode': False, 'kind': kind, 'product': row}), encoding='utf-8')

        class FakeConnection:
            closed = False
            def cursor(self):
                cursor = Mock()
                cursor.fetchall.return_value = []
                return cursor
            def close(self): self.closed = True

        class Listing:
            def __init__(self, test_mode, batch_id, kind):
                self.page_type, self.batch_id = kind, batch_id
                self.max_products, self.db_conn = 1, FakeConnection()
            def initialize(self): return True
            def build_db_item_cache(self, table): return {}

        class Pass:
            def __init__(self, crawler, path):
                self.crawler, self.confirmed_end, self.saved_total = crawler, 1, 1
                self.pages, self.applied = {1: {'status': 'ok', 'records': []}}, {1}
            def collect_primary(self): pass
            def apply_contiguous(self): pass
            def recover_missing(self): pass

        class ReplayCrawler:
            def __init__(self, batch_id, test_mode):
                self.batch_id, self.test_mode, self.account_name = batch_id, test_mode, 'Walmart'
                self.db_conn = None
            def save_detail_result(self, product):
                if succeeds: snapshot.unlink()
                return succeeds
            def save_listing_fallback(self, product, reason):
                if succeeds: snapshot.unlink()
                return succeeds

        class Route:
            def __init__(self, route, backup_only=False): self.route = route
            def close(self): pass

        integrated = Mock()
        integrated.batch_id = batch
        integrated.base_crawler.start_logging.return_value = str(self.root / 'launcher.log')
        pending = RuntimeError('forced batch failure') if failure else 0
        with patch.object(launcher, 'WalmartTVIntegratedCrawler', return_value=integrated), \
             patch.object(lab_chain, 'LabTransport', Route), \
             patch.object(lab_batch, 'WalmartTVMainCrawler', side_effect=lambda **kw: Listing(kind='main', **kw)), \
             patch.object(lab_batch, 'WalmartTVBSRCrawler', side_effect=lambda **kw: Listing(kind='bsr', **kw)), \
             patch.object(lab_batch, 'ListingPass', Pass), \
             patch.object(wmart_tv_dt, 'WalmartTVDetailCrawler', ReplayCrawler), \
             patch.object(lab_batch, 'pending_details', side_effect=pending if failure else None,
                          return_value=0), \
             patch.object(lab_staged_details, 'unranked_candidates', return_value=[]), \
             patch.object(lab_staged_details, 'collect_staged', return_value={}), \
             patch.object(lab_saved_full, 'recover_saved_full', return_value=[]), \
             patch.object(lab_saved_partial, 'recover_saved_partials', return_value=[]), \
             patch.object(wmart_tv_crawl, 'send_walmart_tv_email_report') as email:
            result = launcher.main(['--resume', batch])
        status = json.loads((self.root / batch / 'status.json').read_text(encoding='utf-8'))
        subject, body = email.call_args.args
        return result, status, subject, body, snapshot

    def test_detail_snapshot_replay_can_complete_and_marks_only_detail_url(self):
        result, status, subject, body, snapshot = self.replay_scenario('insert_detail', True)
        self.assertEqual(result, 0)
        self.assertEqual(status['state'], 'complete')
        self.assertEqual(status['resolved_detail_urls'], ['https://www.walmart.com/ip/123'])
        self.assertFalse(snapshot.exists())
        self.assertNotIn('WARNING', subject)
        self.assertNotIn('776655', body)
        self.assertNotIn('detail_records', body)

    def test_listing_only_snapshot_does_not_resolve_detail(self):
        result, status, subject, body, snapshot = self.replay_scenario('insert_listing', True)
        self.assertEqual(result, 1)
        self.assertEqual(status['state'], 'partial')
        self.assertNotIn('https://www.walmart.com/ip/123', status.get('resolved_detail_urls', []))
        self.assertFalse(snapshot.exists())
        self.assertTrue(subject.startswith('WARNING '))
        self.assertNotIn('776655', body)

    def test_failed_snapshot_replay_remains_partial(self):
        result, status, subject, body, snapshot = self.replay_scenario('insert_detail', False)
        self.assertEqual(result, 1)
        self.assertEqual(status['state'], 'partial')
        self.assertNotIn('https://www.walmart.com/ip/123', status.get('resolved_detail_urls', []))
        self.assertTrue(snapshot.exists())
        self.assertEqual(status['pending_recovery_snapshots'], 1)
        self.assertTrue(subject.startswith('WARNING '))

    def test_failed_batch_sends_sos(self):
        result, status, subject, body, snapshot = self.replay_scenario('insert_detail', True, failure=True)
        self.assertEqual(result, 1)
        self.assertEqual(status['state'], 'failed')
        self.assertTrue(subject.startswith('SOS '))


@unittest.skipUnless(os.name == 'nt', 'BAT requires Windows cmd')
class ActualBatArgumentTests(unittest.TestCase):
    def test_bats_forward_real_arguments_and_exit_status(self):
        # The child is a stub launcher that only writes argv, never imports crawler code.
        source = Path(__file__).parent
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            root = project / 'walmart' / 'tv'
            root.mkdir(parents=True)
            (project / 'config.py').write_text("DB_CONFIG = {'host': 'test'}\nEMAIL_CONFIG = {}\n", encoding='utf-8')
            (root / '.venv').mkdir()
            venv = Path(sys.executable).resolve().parent.parent
            shutil.copyfile(venv / 'pyvenv.cfg', root / '.venv' / 'pyvenv.cfg')
            junction = subprocess.run(['cmd', '/c', 'mklink', '/J', str(root / '.venv' / 'Scripts'),
                                       str(venv / 'Scripts')], capture_output=True, text=True, encoding='utf-8', errors='replace')
            if junction.returncode:
                self.skipTest('cannot create temporary venv junction')
            for name in ('run_walmart_tv.bat', 'run_walmart_tv_recovery.bat', 'run_walmart_tv_zenrows_recovery.bat', 'walmart_tv_config_check.py', 'walmart-config.example.py'):
                shutil.copyfile(source / name, root / name)
            (root / 'wmart_tv_launcher.py').write_text(
                'import json, os, sys\nopen(os.environ["BAT_TEST_OUT"], "w").write(json.dumps(sys.argv[1:]))\nsys.exit(37)\n',
                encoding='utf-8')
            target = root / 'args.json'
            env = dict(os.environ, BAT_TEST_OUT=str(target), WALMART_NO_PAUSE='1')
            cases = [
                ('run_walmart_tv.bat', ['--resume', 'test_batch'], ['--resume', 'test_batch']),
                ('run_walmart_tv_recovery.bat', [], ['--resume-latest']),
                ('run_walmart_tv_zenrows_recovery.bat', [], ['--zenrows-recovery', '--resume-latest']),
                ('run_walmart_tv_zenrows_recovery.bat', ['batch_1'], ['--zenrows-recovery', '--resume', 'batch_1']),
            ]
            for name, args, expected in cases:
                with self.subTest(name=name, args=args):
                    result = subprocess.run(['cmd', '/c', str(root / name), *args], env=env,
                                            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15)
                    self.assertEqual(result.returncode, 37, result.stderr)
                    self.assertEqual(json.loads(target.read_text()), expected)
