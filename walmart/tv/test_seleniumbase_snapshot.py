"""The adapter reads the active browser page without a second navigation."""
import json
import io
import runpy
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from walmart.tv.seleniumbase_adapter import SeleniumBaseSession


class SeleniumBaseSnapshotTest(unittest.TestCase):
    def test_worker_snapshot_reads_current_page_without_navigation(self):
        selenium = ModuleType('seleniumbase')
        isolation = ModuleType('seleniumbase_isolation')
        browser = Mock()
        browser.cdp.get_current_url.side_effect = ['https://www.walmart.com/ip/1'] * 2
        browser.cdp.get_page_source.side_effect = ['initial', 'later']
        manager = Mock()
        manager.__enter__ = Mock(return_value=browser)
        manager.__exit__ = Mock(return_value=None)
        selenium.SB = Mock(return_value=manager)
        isolation.blocked_probes = 0
        isolation.install_probe_guard = Mock()
        isolation.free_debug_port = Mock(return_value=12345)
        isolation.verify_debug_owner = Mock()
        incoming = io.StringIO('\n'.join([
            json.dumps({'op': 'fetch', 'url': 'https://www.walmart.com/ip/1'}),
            json.dumps({'op': 'snapshot'}), json.dumps({'op': 'close'}), '']))
        outgoing = io.StringIO()
        worker = Path(__file__).with_name('seleniumbase_worker.py')
        with patch.dict(sys.modules, {'seleniumbase': selenium, 'seleniumbase_isolation': isolation}), \
             patch('sys.stdin', incoming), patch('sys.stdout', outgoing):
            runpy.run_path(str(worker), run_name='__main__')
        replies = [json.loads(line) for line in outgoing.getvalue().splitlines()]
        self.assertEqual([row['status'] for row in replies], ['ready', 'ok', 'ok'])
        self.assertEqual(replies[1]['result'][2], 'initial')
        self.assertEqual(replies[2]['result'][2], 'later')
        browser.activate_cdp_mode.assert_called_once_with('https://www.walmart.com/ip/1')
        browser.cdp.open.assert_not_called()
        browser.sleep.assert_called_once_with(3)

    def test_snapshot_does_not_send_a_fetch_or_replace_initial_result(self):
        session = SeleniumBaseSession.__new__(SeleniumBaseSession)
        session.process = Mock()
        session._read = Mock(side_effect=[
            {'status': 'ok', 'result': [None, 'https://www.walmart.com/ip/1', 'initial']},
            {'status': 'ok', 'result': [None, 'https://www.walmart.com/ip/1', 'later']},
        ])
        initial = session.get('https://www.walmart.com/ip/1')
        snapshot = session.snapshot()
        commands = [json.loads(call.args[0]) for call in session.process.stdin.write.call_args_list]
        self.assertEqual(commands, [{'op': 'fetch', 'url': 'https://www.walmart.com/ip/1'},
                                    {'op': 'snapshot'}])
        self.assertEqual(initial[2], 'initial')
        self.assertEqual(snapshot[2], 'later')

    def test_snapshot_failure_closes_the_worker(self):
        session = SeleniumBaseSession.__new__(SeleniumBaseSession)
        session.process = Mock()
        session._read = Mock(side_effect=TimeoutError('snapshot failed'))
        session.close = Mock()
        with self.assertRaises(TimeoutError):
            session.snapshot()
        session.close.assert_called_once()
