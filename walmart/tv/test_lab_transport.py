import unittest
from unittest.mock import Mock, patch

from walmart.tv import lab_transport


class TransportTests(unittest.TestCase):
    def test_selenium_worker_timeout_closes_before_next_request(self):
        from walmart.tv.seleniumbase_adapter import SeleniumBaseSession
        session = SeleniumBaseSession.__new__(SeleniumBaseSession)
        session.process = Mock()
        session._read = Mock(side_effect=TimeoutError('worker timed out'))
        session.close = Mock()
        with self.assertRaises(TimeoutError):
            session.get('https://www.walmart.com/ip/1')
        session.close.assert_called_once()

    @patch('walmart.tv.lab_transport.configure_ca')
    @patch('walmart.tv.lab_transport.WalmartNextDataClient')
    @patch('walmart.tv.seleniumbase_adapter.SeleniumBaseSession')
    def test_selenium_route_replaces_worker_after_timeout(self, factory, backup, configure):
        first, second = Mock(), Mock()
        first.get.side_effect = TimeoutError('worker timed out')
        second.get.return_value = (None, 'https://www.walmart.com/ip/2', 'page two')
        factory.side_effect = [first, second]
        client = lab_transport.LabTransport('seleniumbase_chrome')
        with self.assertRaises(TimeoutError):
            client._fetch('https://www.walmart.com/ip/1')
        self.assertEqual(client._fetch('https://www.walmart.com/ip/2')[1:],
                         ('https://www.walmart.com/ip/2', 'page two'))
        self.assertEqual(factory.call_count, 2)
        client.close()
        second.close.assert_called_once()

    def make_transport(self):
        client = lab_transport.LabTransport.__new__(lab_transport.LabTransport)
        client.route = 'scrapling'
        client._pace = Mock()
        client.backup = Mock()
        return client

    @patch('walmart.tv.lab_transport.extract_next_data', side_effect=lambda body: {'id': body} if body else None)
    @patch('walmart.tv.lab_transport.is_blocked_html', return_value=False)
    def test_failed_primary_hands_same_url_to_backup(self, blocked, parse):
        client = self.make_transport()
        client._fetch = Mock(return_value=(503, 'https://www.walmart.com/ip/1', ''))
        client.backup.fetch_zenrows_html.return_value = ({'status': 200}, '1')
        result = client.request('https://www.walmart.com/ip/1', lambda data, final: data['id'] == '1')
        self.assertEqual(client._fetch.call_count, 3)
        client.backup.fetch_zenrows_html.assert_called_once_with('https://www.walmart.com/ip/1', js_render=False)
        self.assertEqual(result['data'], {'id': '1'})

    @patch('walmart.tv.lab_transport.extract_next_data', return_value={'id': '1'})
    @patch('walmart.tv.lab_transport.is_blocked_html', return_value=False)
    def test_valid_primary_is_preserved_without_backup(self, blocked, parse):
        client = self.make_transport()
        client._fetch = Mock(return_value=(200, 'https://www.walmart.com/ip/1', 'valid'))
        result = client.request('https://www.walmart.com/ip/1', lambda data, final: data['id'] == '1')
        self.assertEqual(result['data'], {'id': '1'})
        client.backup.fetch_zenrows_html.assert_not_called()

    @patch('walmart.tv.lab_transport.extract_next_data', return_value={'id': 'wrong'})
    @patch('walmart.tv.lab_transport.is_blocked_html', return_value=False)
    def test_mismatched_backup_is_not_accepted(self, blocked, parse):
        client = self.make_transport()
        client._fetch = Mock(return_value=(403, 'https://www.walmart.com/ip/1', ''))
        client.backup.fetch_zenrows_html.return_value = ({'status': 200}, 'wrong')
        result = client.request('https://www.walmart.com/ip/1', lambda data, final: data['id'] == '1')
        self.assertIsNone(result['data'])
        self.assertEqual(client.backup.fetch_zenrows_html.call_count, 2)

    @patch('walmart.tv.lab_transport.extract_next_data', side_effect=lambda body: {'id': body} if body else None)
    @patch('walmart.tv.lab_transport.is_blocked_html', return_value=False)
    def test_primary_pass_does_not_call_backup_until_explicit_recovery(self, blocked, parse):
        client = self.make_transport()
        client._fetch = Mock(side_effect=[(503, 'https://www.walmart.com/ip/1', '')] * 3 +
                                        [(200, 'https://www.walmart.com/ip/2', '2')])
        first = client.request_primary('https://www.walmart.com/ip/1', lambda data, final: data['id'] == '1')
        second = client.request_primary('https://www.walmart.com/ip/2', lambda data, final: data['id'] == '2')
        self.assertIsNone(first['data'])
        self.assertEqual(second['data'], {'id': '2'})
        client.backup.fetch_zenrows_html.assert_not_called()
        client.backup.fetch_zenrows_html.return_value = ({'status': 200}, '1')
        recovery = client.request_backup('https://www.walmart.com/ip/1', lambda data, final: data['id'] == '1')
        self.assertEqual(recovery['data'], {'id': '1'})
        self.assertEqual(client.backup.fetch_zenrows_html.call_count, 1)


if __name__ == '__main__':
    unittest.main()

