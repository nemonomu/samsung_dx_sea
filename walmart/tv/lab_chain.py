"""Ordered request-level fallback for the Walmart TV integrated BAT."""
import threading

from walmart.tv.lab_transport import LabTransport


class ChainedTransport:
    route = 'scrapling'
    routes = ('scrapling', 'curl_cffi_chrome', 'seleniumbase_chrome')

    def __init__(self, backup_only=False):
        self.control = LabTransport('scrapling', backup_only=True)
        self.clients = {}
        self.backup_only = backup_only
        self.event_path = None
        self.evidence_dir = None
        self.manual_verification = False
        self._request_lock = threading.RLock()

    def __getattr__(self, name):
        return getattr(self._prepare(self.control), name)

    def _prepare(self, client):
        client.event_path = self.event_path
        client.evidence_dir = self.evidence_dir
        client.manual_verification = self.manual_verification
        client.request_counts = self.control.request_counts
        return client

    def request_primary(self, url, accept, max_attempts=3, *, expected_recovery_sku=None):
        with self._request_lock:
            return self._request_primary(url, accept, max_attempts, expected_recovery_sku)

    def _request_primary(self, url, accept, max_attempts, expected_recovery_sku):
        if self.backup_only:
            raise RuntimeError('primary routes disabled during ZenRows recovery')
        attempts = []
        for route in self.routes[:max(0, max_attempts)]:
            self.current_route = route
            try:
                if route not in self.clients:
                    self.clients[route] = LabTransport(route)
                result = self._prepare(self.clients[route]).request_primary(
                    url, accept, max_attempts=1, expected_recovery_sku=expected_recovery_sku)
            except Exception as exc:
                attempt = {'route': route, 'valid': False, 'error': type(exc).__name__}
                attempts.append(attempt)
                self._prepare(self.control)._event(url, 'route_failed', attempt)
                continue
            attempts.extend(result.get('attempts') or [])
            if result.get('data'):
                result['attempts'] = attempts
                return result
        return {'data': None, 'html': '', 'attempts': attempts, 'final_url': None}

    def request_backup(self, url, accept):
        with self._request_lock:
            return self._prepare(self.control).request_backup(url, accept)

    def capture_similar_btf(self, url, current_item, next_data, route, expected_zip=None, location_zip=None,
                            html=None):
        """Run the similar-items API call on the same route and session that served the detail page."""
        with self._request_lock:
            client = self.clients.get(route)
            if self.backup_only or client is None or not hasattr(client, 'capture_similar_btf'):
                return {'names': None, 'status': 'unverified', 'meta': {'reason': 'btf_route_unavailable'}}
            return self._prepare(client).capture_similar_btf(
                url, current_item, next_data, expected_zip=expected_zip, location_zip=location_zip, html=html)

    def capture_similar(self, url, current_item, expected_zip=None, reuse=False,
                        initial_html=None, initial_final_url=None, wait_seconds=7):
        with self._request_lock:
            if self.backup_only:
                return {'names': None, 'status': 'unverified', 'meta': {'reason': 'backup_only'}}
            if 'seleniumbase_chrome' not in self.clients:
                if reuse:
                    return {'names': None, 'status': 'unverified', 'meta': {'reason': 'same_page_unavailable'}}
                try:
                    self.clients['seleniumbase_chrome'] = LabTransport('seleniumbase_chrome')
                except Exception as exc:
                    return {'names': None, 'status': 'unverified', 'meta': {'reason': type(exc).__name__}}
            client = self._prepare(self.clients['seleniumbase_chrome'])
            return client.capture_similar(url, current_item, expected_zip=expected_zip, reuse=reuse,
                                          initial_html=initial_html, initial_final_url=initial_final_url,
                                          wait_seconds=wait_seconds)

    def close(self):
        for client in self.clients.values():
            try:
                client.close()
            except Exception as exc:
                print(f'[ROUTE CLOSE FAILED] error={type(exc).__name__}', flush=True)
        self.control.close()
