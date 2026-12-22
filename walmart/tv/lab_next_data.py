"""Connect the laboratory route to the existing Walmart NextData consumers."""
from urllib.parse import parse_qs, urlparse
from datetime import datetime, timezone

from walmart.tv.wmart_tv_next_data import (
    WalmartNextDataClient, get_initial_data, item_id_from_url, response_zip,
    extract_next_data, parse_similar_product_names, parse_similar_product_names_from_html,
    parse_similar_product_names_from_json_response, product_scope_query_params,
)


class WalmartLabClient(WalmartNextDataClient):
    def __init__(self, transport, phase, expected_zip=None):
        super().__init__(direct_enabled=False, renderer=None)
        if phase not in ('primary', 'backup'):
            raise ValueError('invalid collection phase')
        self.transport = transport
        self.phase = phase
        self.expected_zip = expected_zip
        self.failed_urls = set()
        self.primary_attempts = {}
        self.similar_deferred = False
        self.last_result = None

    def fetch_next_data(self, url, direct_retries=1, use_zenrows=True,
                        js_render_fallback=True, accept_response=None, *,
                        accept_direct_review=None, expected_recovery_sku=None):
        parsed = urlparse(url)
        validation = {}

        def reject(reason):
            validation['reason'] = reason
            return False

        def accept(data, final):
            if parsed.scheme != 'https' or parsed.hostname != 'www.walmart.com':
                return reject('invalid_request_host')
            if final:
                destination = urlparse(final)
                if destination.scheme != 'https' or destination.hostname != 'www.walmart.com':
                    return reject('final_host_mismatch')
            if not self._usable_detail_or_review(url, data):
                return reject('data_scope_or_content_invalid')
            if parsed.path.startswith('/ip/'):
                item = item_id_from_url(url)
                product = get_initial_data(data).get('product') or {}
                actual = (product.get('usItemId') or product.get('id')
                          or item_id_from_url(product.get('canonicalUrl') or ''))
                if not item or not actual:
                    return reject('product_id_mismatch')
                # Detail callers apply the existing same-item/redirect name rule.
                if accept_response is None and str(actual) != str(item):
                    return reject('product_id_mismatch')
                if final and accept_response is None and str(item_id_from_url(final)) != str(item):
                    return reject('final_product_id_mismatch')
                scope = product_scope_query_params(url)
                response_query = data.get('query') or {}
                if any(str(response_query.get(key) or '') != str(value) for key, value in scope.items()):
                    return reject('product_option_mismatch')
                if final and product_scope_query_params(final) != scope:
                    return reject('final_option_mismatch')
                alternate_route = (self.phase == 'primary' and hasattr(self.transport, 'current_route')
                                   and self.transport.current_route != self.transport.route)
                if (self.phase == 'backup' or alternate_route) and (not self.expected_zip or response_zip(data) != self.expected_zip):
                    validation['observed_zip'] = response_zip(data)
                    return reject('backup_location_mismatch_or_unverified')
            elif parsed.path.startswith('/reviews/') and final:
                if str(item_id_from_url(final)) != str(item_id_from_url(url)):
                    return reject('final_review_product_mismatch')
            elif parsed.path.startswith('/search'):
                expected = parse_qs(parsed.query)
                observed = data.get('query') or {}
                for key in ('q', 'sort', 'page'):
                    value = expected.get(key, [None])[0]
                    actual = observed.get(key)
                    if key == 'page' and value == '1' and actual is None:
                        continue
                    if str(value or '').lower() != str(actual or '').lower():
                        return reject('listing_query_mismatch')
                if final:
                    final_query = parse_qs(urlparse(final).query)
                    if any(final_query.get(key, []) != expected.get(key, []) for key in ('q', 'sort')):
                        return reject('final_listing_query_mismatch')
            if accept_response is not None and not accept_response(data):
                return reject('caller_validation_failed')
            current_route = getattr(self.transport, 'current_route', self.transport.route)
            if (self.phase == 'primary' and current_route != 'seleniumbase_chrome'
                    and parsed.path.startswith('/reviews/')
                    and accept_direct_review is not None and not accept_direct_review(data)):
                return reject('review_incomplete_or_repeated')
            validation.clear()
            return True

        if self.phase == 'primary':
            remaining = max(0, 3 - self.primary_attempts.get(url, 0))
            if remaining:
                result = self.transport.request_primary(
                    url, accept, max_attempts=remaining, expected_recovery_sku=expected_recovery_sku)
                self.primary_attempts[url] = self.primary_attempts.get(url, 0) + len(result.get('attempts') or [])
            else:
                result = {'data': None, 'html': '', 'final_url': None,
                          'attempts': [{'route': self.transport.route, 'error': 'primary_attempt_budget_exhausted'}]}
        else:
            result = self.transport.request_backup(url, accept)
        data = result.get('data')
        attempts = result.get('attempts') or []
        if not data and attempts and validation:
            attempts[-1].update({'validation_reason': validation.get('reason'),
                                 'observed_zip': validation.get('observed_zip')})
            self.transport._event(url, 'validation_rejected', {'phase': self.phase,
                                  'reason': validation.get('reason'),
                                  'observed_zip': validation.get('observed_zip')})
        if data:
            self.failed_urls.discard(url)
            source = (attempts[-1].get('route') if attempts else None)
            meta = dict(attempts[-1]) if attempts else {}
            meta.update(location_zip=response_zip(data), location_verified=False,
                        final_url=result.get('final_url'))
            if (self.phase == 'primary' and parsed.path.startswith('/ip/')
                    and source == 'seleniumbase_chrome' and hasattr(self.transport, 'capture_similar')):
                product = get_initial_data(data).get('product') or {}
                item = product.get('usItemId') or product.get('id') or item_id_from_url(product.get('canonicalUrl') or '')
                captured = self.transport.capture_similar(
                    url, current_item=item, expected_zip=meta.get('location_zip'), reuse=True,
                    initial_html=result.get('html'), initial_final_url=result.get('final_url'), wait_seconds=7)
                meta['similar_names'] = captured.get('names')
                meta['similar_capture'] = captured.get('meta')
            self.last_result = {'next_data': data, 'html': result.get('html') or '', 'source': source,
                                'meta': meta, 'attempts': attempts}
            return self.last_result
        self.failed_urls.add(url)
        self.last_result = {'next_data': None, 'html': '', 'source': None, 'meta': None, 'attempts': attempts}
        return self.last_result

    def _similar_from_detail_session(self, url, current_item, prior):
        """Use the detail response already in hand; only HTTP routes can post with their own session."""
        route = prior.get('source')
        data = prior.get('next_data')
        if (route not in ('scrapling', 'curl_cffi_chrome') or not data or not current_item
                or not hasattr(self.transport, 'capture_similar_btf')):
            return None
        product = get_initial_data(data).get('product') or {}
        actual = product.get('usItemId') or item_id_from_url(product.get('canonicalUrl') or '')
        if str(actual) != str(current_item):
            return None
        return self.transport.capture_similar_btf(
            url, current_item, data, route, expected_zip=self.expected_zip,
            location_zip=(prior.get('meta') or {}).get('location_zip'), html=prior.get('html'))

    def fetch_similar_product_names(self, url, current_item=None, wait_ms=6000,
                                    limit=30, *, browser_blocked=False):
        if self.phase == 'primary':
            prior = self.last_result or {}
            result = {'names': None, 'status': 'unverified', 'meta': {'reason': 'browser_unavailable'}}
            btf = self._similar_from_detail_session(url, current_item, prior)
            if btf is not None and btf.get('status') in ('ok', 'not_provided'):
                names = btf.get('names')
                self.similar_deferred = False
                return {'names': names, 'source': btf['meta'].get('route') if names else None,
                        'meta': {**btf['meta'], 'status': btf['status'], 'similar_count': btf['meta'].get('similar_count', 0),
                                 'deferred': False}, 'attempts': []}
            if btf is not None:
                result = btf  # keep the reason if the browser path is also unavailable
            if not browser_blocked and hasattr(self.transport, 'capture_similar'):
                result = self.transport.capture_similar(
                    url, current_item=current_item,
                    expected_zip=(prior.get('meta') or {}).get('location_zip'),
                    reuse=prior.get('source') == 'seleniumbase_chrome', wait_seconds=5)
            names = result.get('names')
            self.similar_deferred = not bool(names) and result.get('status') != 'not_provided'
            return {'names': names, 'source': 'seleniumbase_chrome' if names else None,
                    'meta': {**(result.get('meta') or {}), 'deferred': self.similar_deferred}, 'attempts': []}
        self.transport._pace()
        started = datetime.now(timezone.utc).isoformat()
        self.transport._event(url, 'request_started', {'route': 'zenrows_json', 'started_at_utc': started})
        try:
            meta, payload = self.fetch_zenrows_json_response(url, wait_ms=wait_ms)
            delay = self.transport._honor_retry_after(meta.get('status'), meta.get('retry_after'))
            evidence = self.transport._evidence(url, 'zenrows_json', '', meta.get('status'), payload=payload)
            data = extract_next_data(payload.get('html') or '') if isinstance(payload, dict) else None
            product = get_initial_data(data).get('product') or {}
            actual = product.get('usItemId') or item_id_from_url(product.get('canonicalUrl') or '')
            valid = bool(meta.get('status') == 200 and not meta.get('blocked') and current_item
                         and str(actual) == str(current_item))
            self.similar_deferred = not valid
            meta['location_zip'] = response_zip(data) if data else None
            meta['final_url_verified'] = False
            names = parse_similar_product_names_from_json_response(
                payload, current_item=current_item, limit=limit,
            ) if valid else None
            self.transport._event(url, 'request_finished', {'route': 'zenrows_json', 'status': meta.get('status'),
                                  'valid': bool(valid), 'retry_after_seconds': delay, 'started_at_utc': started,
                                  'evidence': evidence})
            return {'names': names, 'source': meta.get('source'), 'meta': meta, 'attempts': [meta]}
        except Exception as exc:
            self.similar_deferred = True
            self.transport._event(url, 'request_finished', {'route': 'zenrows_json', 'valid': False,
                                  'error': type(exc).__name__, 'started_at_utc': started})
            return {'names': None, 'source': 'zenrows_json',
                    'meta': {'error': type(exc).__name__}, 'attempts': []}
