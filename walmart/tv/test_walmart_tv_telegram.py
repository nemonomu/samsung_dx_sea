import io
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from common import sea_telegram
from walmart.tv import walmart_tv_telegram as telegram


class TelegramTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(telegram, 'ROOT', Path(folder)))

    def test_test_batches_skip_both_telegram_transports(self):
        with patch.object(telegram, 'send_local') as send_local, \
             patch.object(telegram.subprocess, 'run') as load_windows_settings, \
             patch.object(telegram, 'urlopen') as send_windows:
            for batch_id in ('w_test', 't_w_20261202_173746'):
                with self.subTest(batch_id=batch_id):
                    telegram.send({'state': 'failed', 'batch_id': batch_id}, Mock())
        send_local.assert_not_called()
        load_windows_settings.assert_not_called()
        send_windows.assert_not_called()

    def test_local_settings_take_priority_over_windows_settings(self):
        config = telegram.ROOT / '.env.telegram'
        config.write_text('TELEGRAM_BOT_TOKEN=123:fake-token\nTELEGRAM_CHAT_ID=-456\n', encoding='utf-8')
        with patch.object(telegram.subprocess, 'run') as run, \
             patch.object(sea_telegram, 'urlopen', return_value=io.BytesIO(b'{"ok": true}')) as send:
            self.assertEqual(telegram.send({'state': 'complete', 'batch_id': 'w_1'}), '발송 성공')
        run.assert_not_called()
        send.assert_called_once()
        payload = parse_qs(send.call_args.args[0].data.decode('utf-8'))
        self.assertEqual(payload['chat_id'], ['-456'])
        self.assertIn('w_1', payload['text'][0])

    def test_messages_distinguish_completion_partial_and_interruption(self):
        status = {'batch_id': 'w_1', 'state': 'partial',
                  'stages': {'main': {'saved': 3, 'target': 5, 'failed_pages': [2]}},
                  'pending_details': 2, 'pending_recovery_snapshots': 1,
                  'errors': [{'stage': 'bsr_primary', 'error': 'TimeoutError'}]}
        text = telegram.message(status, 'test.log')
        self.assertTrue(text.startswith('🟠 [미국 Walmart TV] 부분 수집\n\n'))
        self.assertIn('MAIN: 3 / 5', text)
        self.assertIn('미확인 페이지: [2]', text)
        self.assertIn('TimeoutError', text)
        self.assertIn('test.log', text)
        status['state'] = 'complete'
        self.assertNotIn('TimeoutError', telegram.message(status))
        status['state'] = 'interrupted'
        status['pending_counts_unverified'] = True
        self.assertIn('이전 기록', telegram.message(status))

    def test_missing_settings_does_not_invoke_powershell_or_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
             patch.object(telegram.subprocess, 'run') as run, patch.object(telegram, 'urlopen') as send:
            self.assertEqual(telegram.send({}), '미설정')
            run.assert_not_called()
            send.assert_not_called()

    def test_carrefour_settings_send_one_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'CarrefourTV' / 'telegram.xml'
            settings.parent.mkdir()
            settings.write_text('placeholder', encoding='utf-8')
            powershell = Mock(stdout=json.dumps({'token': 'fake-token', 'chat_id': '123'}))
            response = io.BytesIO(b'{"ok": true}')
            with patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
                 patch.object(telegram.subprocess, 'run', return_value=powershell) as run, \
                 patch.object(telegram, 'urlopen', return_value=response) as send:
                self.assertEqual(telegram.send({'state': 'complete', 'batch_id': 'w_1'}), '발송 성공')
            run.assert_called_once()
            send.assert_called_once()
            request = send.call_args.args[0]
            payload = parse_qs(request.data.decode('utf-8'))
            self.assertEqual(payload['chat_id'], ['123'])
            self.assertIn('[미국 Walmart TV] 완료', payload['text'][0])

    def test_notification_failure_is_nonfatal_and_hides_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'WalmartUSTV' / 'telegram.xml'
            settings.parent.mkdir()
            settings.write_text('placeholder', encoding='utf-8')
            with patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
                 patch.object(telegram.subprocess, 'run', side_effect=RuntimeError('sensitive')):
                outcome = telegram.send({'state': 'failed'})
            self.assertIn('발송 실패', outcome)
            self.assertNotIn('sensitive', outcome)

    def test_telegram_rejection_reports_status_without_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'CarrefourTV' / 'telegram.xml'
            settings.parent.mkdir()
            settings.touch()
            config = Mock(stdout=json.dumps({'token': 'secret-token', 'chat_id': '123'}))
            error = HTTPError('https://example.invalid/botsecret-token', 403, 'forbidden', None, None)
            with patch.dict('os.environ', {'LOCALAPPDATA': tmp}), \
                 patch.object(telegram.subprocess, 'run', return_value=config), \
                 patch.object(telegram, 'urlopen', side_effect=error):
                self.assertEqual(telegram.send({}), '발송 실패 (Telegram HTTP 403)')

    def test_launcher_reports_startup_error_once(self):
        from walmart.tv import wmart_tv_launcher
        with patch.object(wmart_tv_launcher, '_run', side_effect=OSError('test')), \
             patch.object(telegram, 'send', return_value='mock') as send:
            with self.assertRaises(OSError):
                wmart_tv_launcher.main([])
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]['state'], 'failed')

    def test_launcher_does_not_repeat_batch_notification(self):
        from walmart.tv import wmart_tv_launcher
        def failed_after_notification(args, context):
            context['crawler'] = Mock(_telegram_attempted=True)
            raise OSError('test')
        with patch.object(wmart_tv_launcher, '_run', side_effect=failed_after_notification), \
             patch.object(telegram, 'send', return_value='mock') as send:
            with self.assertRaises(OSError):
                wmart_tv_launcher.main([])
        send.assert_not_called()

    def test_unexpected_notification_exception_does_not_fail_collection(self):
        from walmart.tv import lab_batch, lab_chain, wmart_tv_launcher
        crawler = Mock()
        crawler.batch_id = 'w_1'
        crawler._telegram_status = {'state': 'complete', 'batch_id': 'w_1'}
        transport = Mock()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(wmart_tv_launcher, 'STATE_ROOT', Path(tmp)), \
             patch.object(wmart_tv_launcher, 'batch_lock', return_value=nullcontext(True)), \
             patch.object(wmart_tv_launcher, 'WalmartTVIntegratedCrawler', return_value=crawler), \
             patch.object(wmart_tv_launcher, 'runtime_info', return_value={}), \
             patch.object(lab_chain, 'ChainedTransport', return_value=transport), \
             patch.object(lab_batch, 'run_lab_batch', return_value=True), \
             patch.object(telegram, 'send', side_effect=RuntimeError('test')):
            self.assertEqual(wmart_tv_launcher.main([]), 0)
        transport.close.assert_called_once()

    def test_transport_close_failure_notifies_failure_once(self):
        from walmart.tv import lab_batch, lab_chain, wmart_tv_launcher
        crawler = Mock()
        crawler.batch_id = 'w_1'
        crawler._telegram_status = {'state': 'complete', 'batch_id': 'w_1'}
        transport = Mock()
        transport.close.side_effect = OSError('test')
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(wmart_tv_launcher, 'STATE_ROOT', Path(tmp)), \
             patch.object(wmart_tv_launcher, 'batch_lock', return_value=nullcontext(True)), \
             patch.object(wmart_tv_launcher, 'WalmartTVIntegratedCrawler', return_value=crawler), \
             patch.object(wmart_tv_launcher, 'runtime_info', return_value={}), \
             patch.object(lab_chain, 'ChainedTransport', return_value=transport), \
             patch.object(lab_batch, 'run_lab_batch', return_value=True), \
             patch.object(telegram, 'send', return_value='mock') as send:
            with self.assertRaises(OSError):
                wmart_tv_launcher.main([])
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]['state'], 'failed')

    def test_notification_result_is_recorded_in_batch_log(self):
        from walmart.tv import wmart_tv_launcher
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'launcher.log'
            with patch.object(telegram, 'send', return_value='발송 실패'):
                wmart_tv_launcher._notify(None, {'state': 'partial'}, path)
            self.assertIn('[TELEGRAM] 발송 실패', path.read_text(encoding='utf-8'))

    def test_notification_never_opens_integer_or_mock_as_log(self):
        from walmart.tv import wmart_tv_launcher
        with patch.object(telegram, 'send', return_value='mock'), patch('builtins.open') as opened:
            wmart_tv_launcher._notify(None, {'state': 'complete'}, 1)
            wmart_tv_launcher._notify(None, {'state': 'complete'}, Mock())
        opened.assert_not_called()


if __name__ == '__main__':
    unittest.main()
