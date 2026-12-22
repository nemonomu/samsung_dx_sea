"""Experimental Walmart transport; the integrated collector is not wired yet."""
import os
import sys
import time
import tempfile
import msvcrt
import json
import hashlib
import re
import uuid
import shutil
import threading
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse, urlencode

if __package__:
    from .wmart_tv_next_data import (WalmartNextDataClient, extract_next_data, is_blocked_html,
                                     parse_listing_products, parse_detail_product, parse_review_page,
                                     parse_similar_product_names_from_json_response, response_zip,
                                     parse_similar_product_names_from_html, parse_similar_product_names,
                                     item_id_from_url, get_initial_data, product_scope_query_params,
                                     build_btf_request, parse_btf_similar)
    from walmart.tv import btf_hash
    from .verification_page import is_verification_page
else:
    from wmart_tv_next_data import (WalmartNextDataClient, extract_next_data, is_blocked_html,
                                   parse_listing_products, parse_detail_product, parse_review_page,
                                   parse_similar_product_names_from_json_response, response_zip,
                                   parse_similar_product_names_from_html, parse_similar_product_names,
                                   item_id_from_url, get_initial_data, product_scope_query_params,
                                   build_btf_request, parse_btf_similar)
    import btf_hash
    from verification_page import is_verification_page

_ca_lock = threading.Lock()


def configure_ca():
    with _ca_lock:
        if not any(os.environ.get(k) for k in ('SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'REQUESTS_CA_BUNDLE')):
            import certifi
            cert = Path(tempfile.gettempdir()) / 'crawler_lab_cacert.pem'
            with tempfile.NamedTemporaryFile(dir=cert.parent, delete=False) as temporary:
                staged = Path(temporary.name)
            try:
                shutil.copyfile(certifi.where(), staged)
                os.replace(staged, cert)
            finally:
                staged.unlink(missing_ok=True)
            os.environ['SSL_CERT_FILE'] = str(cert)

REQUEST_SPACING = 5.0
BLOCKED_REQUEST_SPACING = 10.1  # used for the rest of the process after a 401/403/429
MANUAL_VERIFICATION_TIMEOUT = 180
_block_seen = False


def current_spacing():
    return max(REQUEST_SPACING, BLOCKED_REQUEST_SPACING) if _block_seen else REQUEST_SPACING
_SENSITIVE = re.compile(r'auth|token|cookie|password|secret|session|email|phone|street|addressline|first.?name|last.?name|full.?name|user.?name|customer.?name|recipient|personal|shipping.?address|delivery.?address|billing.?address|user.?id|customer.?id', re.I)
_EMAIL = re.compile(r'[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}', re.I)
_SECRET_QUERY = re.compile(r'(?i)(apikey|api_key|token|session|password)=([^&\s"\']+)')


def sanitize_evidence(value):
    if isinstance(value, dict):
        named_secret = isinstance(value.get('name'), str) and bool(_SENSITIVE.search(value['name']))
        return {key: ('[redacted]' if _SENSITIVE.search(str(key)) or (named_secret and str(key).lower() == 'value')
                      or str(key).lower() in ('headers', 'requestheaders', 'responseheaders')
                      else sanitize_evidence(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_evidence(item) for item in value]
    if isinstance(value, str):
        return _SECRET_QUERY.sub(r'\1=[redacted]', _EMAIL.sub('[redacted-email]', value))
    return value


def verification_log_url(url):
    parsed = urlparse(url or '')
    query = parse_qs(parsed.query)
    public_query = {key: query[key] for key in ('q', 'sort', 'page') if key in query}
    return parsed._replace(netloc=parsed.netloc.rsplit('@', 1)[-1],
                           query=urlencode(public_query, doseq=True), fragment='').geturl()


class LabTransport:
    def __init__(self, route, backup_only=False):
        self.route = route
        self.manual_verification = False
        self.request_counts = Counter()
        self._fetch = None
        self._close = lambda: None
        configure_ca()
        if backup_only:
            pass
        elif route == 'scrapling':
            from scrapling.fetchers import Fetcher
            jar = {}
            def fetch(url):
                response = Fetcher.get(url, timeout=30, retries=0, stealthy_headers=False)
                jar.update(dict(getattr(response, 'cookies', {}) or {}))
                retry_after = next((value for key, value in response.headers.items()
                                    if str(key).lower() == 'retry-after'), None)
                return (response.status, str(response.url), response.body.decode('utf-8', 'replace'), retry_after)
            def post(url, headers, body):
                response = Fetcher.post(url, json=body, headers=headers, cookies=jar, timeout=30,
                                        retries=0, stealthy_headers=False)
                retry_after = next((value for key, value in response.headers.items()
                                    if str(key).lower() == 'retry-after'), None)
                return response.status, response.body.decode('utf-8', 'replace'), retry_after
            self._fetch, self._post = fetch, post
        elif route == 'curl_cffi_chrome':
            from curl_cffi import requests as curl_requests
            client = curl_requests.Session(impersonate='chrome')
            def fetch(url):
                response = client.get(url, timeout=45)
                return response.status_code, str(response.url), response.text, response.headers.get('retry-after')
            def post(url, headers, body):
                response = client.post(url, json=body, headers=headers, timeout=45)
                return response.status_code, response.text, response.headers.get('retry-after')
            self._fetch, self._close, self._post = fetch, client.close, post
        elif route == 'seleniumbase_chrome':
            from walmart.tv.seleniumbase_adapter import SeleniumBaseSession
            state = {'client': None, 'requested_url': None}
            def ensure_browser():
                if state['client'] is None:
                    state['client'] = SeleniumBaseSession(headed=self.manual_verification)
            def fetch(url):
                ensure_browser()
                try:
                    result = state['client'].get(url)
                    state['requested_url'] = url
                    return result
                except Exception:
                    close()
                    raise
            def snapshot(timeout=90):
                if state['client'] is None:
                    raise RuntimeError('no active Selenium session')
                try:
                    return state['client'].snapshot(timeout)
                except Exception:
                    close()
                    raise
            def close():
                if state['client'] is not None:
                    state['client'].close()
                    state['client'] = None
                    state['requested_url'] = None
            self._fetch, self._close = fetch, close
            self._snapshot, self._selenium_state = snapshot, state
            self._ensure_browser = ensure_browser
        else:
            raise ValueError('unknown transport')
        self.backup = WalmartNextDataClient(direct_enabled=False)

    def _check_verification(self, url, response, purpose, *, accept=None, expected_sku=None):
        _, final, body = response[:3]
        if not is_verification_page(body, final):
            return response, None

        incident = uuid.uuid4().hex
        info = {'id': incident, 'route': self.route, 'purpose': purpose,
                'requested_url': verification_log_url(url), 'verification_url': verification_log_url(final),
                'detected_at_utc': datetime.now(timezone.utc).isoformat()}
        self.request_counts['verification_detected'] += 1
        self._event(url, 'verification_detected', info)
        outcome = 'manual_unavailable'
        try:
            directory = getattr(self, 'evidence_dir', None)
            if directory:
                try:
                    path = Path(directory).resolve() / f'verification_{incident}.png'
                    path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        capture_error = self._selenium_state['client'].verification_screenshot(final, path)
                    except Exception:
                        self._close()
                        raise
                    if not capture_error and not path.is_file():
                        capture_error = 'screenshot_missing'
                    info['screenshot'] = path.name if not capture_error else None
                    if capture_error:
                        info['screenshot_error'] = capture_error
                except Exception as exc:
                    info['screenshot_error'] = type(exc).__name__
            else:
                info['screenshot_error'] = 'evidence_directory_unavailable'
            self._event(url, 'verification_capture', info)
            if not self.manual_verification:
                return response, outcome

            print(f'[WALMART VERIFICATION] {incident} Open the Walmart TV Chrome tab and verify manually. '
                  f'Waiting up to {MANUAL_VERIFICATION_TIMEOUT} seconds. '
                  f'Target: {info["requested_url"]}', flush=True)
            deadline = time.monotonic() + MANUAL_VERIFICATION_TIMEOUT
            outcome = 'timed_out'
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    candidate = self._snapshot(timeout=min(15, remaining))
                except Exception:
                    outcome = 'browser_error'
                    break
                _, candidate_url, candidate_body = candidate[:3]
                if (candidate_url and not is_blocked_html(candidate_body, candidate_url)
                        and not is_verification_page(candidate_body, candidate_url)):
                    data = extract_next_data(candidate_body)
                    if data:
                        rejection = None
                        if urlparse(url).path.startswith('/ip/'):
                            from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
                            rejection = WalmartTVDetailCrawler.recovery_detail_error(
                                url, candidate_url, data, candidate_body, expected_sku)
                        if not rejection and accept is not None and not accept(data, candidate_url):
                            rejection = 'existing_validation_rejected'
                        if not rejection:
                            outcome = 'cleared'
                            info.pop('validation_error', None)
                            return candidate, outcome
                        outcome = 'product_not_verified'
                        info['validation_error'] = rejection
                time.sleep(max(0, min(1, deadline - time.monotonic())))
            return response, outcome
        except KeyboardInterrupt:
            outcome = 'interrupted'
            raise
        finally:
            key = 'verification_cleared' if outcome == 'cleared' else 'verification_failed'
            self.request_counts[key] += 1
            self._event(url, 'verification_finished', {
                **info, 'outcome': outcome, 'finished_at_utc': datetime.now(timezone.utc).isoformat()})
            print(f'[WALMART VERIFICATION] {incident} outcome={outcome}', flush=True)

    def capture_similar(self, url, current_item, expected_zip=None, reuse=False,
                        initial_html=None, initial_final_url=None, wait_seconds=7):
        """Read the existing browser page, or navigate once to capture its recommendation area."""
        requested = False
        started_at = None
        def unverified(reason, location=None, final=None):
            if requested:
                self._event(url, 'request_finished', {'route': self.route, 'purpose': 'similar',
                                                       'valid': False, 'reason': reason,
                                                       'started_at_utc': started_at})
            return {'names': None, 'status': 'unverified', 'meta': {
                'reason': reason, 'location_zip': location, 'final_url': final,
                'same_session': bool(reuse)}}

        if self.route != 'seleniumbase_chrome' or not current_item:
            return unverified('browser_or_item_unavailable')
        try:
            state = self._selenium_state
            if reuse:
                if state.get('client') is None or state.get('requested_url') != url:
                    return unverified('same_page_unavailable')
                if initial_html is not None and initial_final_url:
                    final, body = initial_final_url, initial_html
                else:
                    _, final, body = self._snapshot()[:3]
            else:
                self._ensure_browser()
                self._pace()
                started_at = datetime.now(timezone.utc).isoformat()
                self._event(url, 'request_started', {'route': self.route, 'purpose': 'similar',
                                                      'started_at_utc': started_at})
                requested = True
                _, final, body = self._fetch(url)[:3]
            deadline = time.monotonic() + max(0, wait_seconds)
            while True:
                response, verification = self._check_verification(url, (None, final, body), 'similar')
                _, final, body = response[:3]
                if verification and verification != 'cleared':
                    return unverified('verification_' + verification, final=final)
                parsed_url = urlparse(str(final or ''))
                data = extract_next_data(body or '')
                product = get_initial_data(data).get('product') if data else None
                product = product if isinstance(product, dict) else {}
                actual = product.get('usItemId') or item_id_from_url(product.get('canonicalUrl') or '')
                scope = product_scope_query_params(url)
                query = data.get('query') or {} if isinstance(data, dict) else {}
                location = response_zip(data) if data else None
                if (parsed_url.scheme != 'https' or parsed_url.hostname != 'www.walmart.com'
                        or str(item_id_from_url(final) or '') != str(current_item)
                        or product_scope_query_params(final) != scope
                        or any(str(query.get(key) or '') != str(value) for key, value in scope.items())
                        or is_blocked_html(body or '', final) or str(actual or '') != str(current_item)
                        or not WalmartNextDataClient._usable_detail_or_review(url, data)):
                    return unverified('page_identity_or_option_mismatch', location, final)
                if ((expected_zip and location != expected_zip) or
                        (not reuse and (not expected_zip or not location))):
                    return unverified('location_mismatch_or_unverified', location, final)
                names = (parse_similar_product_names_from_html(body)
                         or parse_similar_product_names(data, current_item=current_item))
                if names:
                    if requested:
                        self._event(url, 'request_finished', {'route': self.route, 'purpose': 'similar',
                                                               'valid': True, 'started_at_utc': started_at})
                    return {'names': names, 'status': 'ok', 'meta': {
                        'location_zip': location, 'final_url': final, 'same_session': bool(reuse),
                        'location_verified': bool(expected_zip and location == expected_zip)}}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return unverified('similar_not_found', location, final)
                time.sleep(min(1, remaining))
                _, final, body = self._snapshot()[:3]
        except Exception as exc:
            return unverified(type(exc).__name__)

    def capture_similar_btf(self, url, current_item, next_data, expected_zip=None, location_zip=None, html=None):
        """Replay the page's below-the-fold API with the session that fetched the detail (no browser)."""
        def result(status, names=None, **meta):
            return {'names': names, 'status': status, 'meta': {'route': self.route, 'btf': True, **meta}}
        post = getattr(self, '_post', None)
        if post is None or not current_item:
            return result('unverified', reason='btf_route_unavailable')
        if expected_zip and location_zip != expected_zip:
            return result('unverified', reason='location_mismatch_or_unverified', location_zip=location_zip)
        refresh, last = False, None
        for _ in range(2):
            query_hash, hash_source = btf_hash.resolve(next_data, html, refresh=refresh)
            request, reason = build_btf_request(current_item, next_data, url, query_hash)
            if request is None:
                return result('unverified', reason=reason)
            last = self._post_btf(post, request, current_item, url, hash_source)
            # A stale persisted-query hash answers with a client error other than rate limiting; look it up once more.
            stale = (last['meta'].get('http_status') in (400, 404, 412) or last['meta'].get('reason') == 'btf_response_invalid')
            if not stale or refresh or hash_source in ('env', 'discovered'):
                return last
            refresh = True
        return last

    def _post_btf(self, post, request, current_item, url, hash_source):
        api, headers, body = request
        def result(status, names=None, **meta):
            return {'names': names, 'status': status, 'meta': {'route': self.route, 'btf': True,
                                                               'hash_source': hash_source, **meta}}
        self._pace()
        started_at = datetime.now(timezone.utc).isoformat()
        self._event(api, 'request_started', {'route': self.route, 'purpose': 'similar_btf',
                                              'started_at_utc': started_at})
        valid, info = False, {}
        try:
            status, text, retry_after = post(api, headers, body)
            delay = self._honor_retry_after(status, retry_after)
            info = {'http_status': status, 'retry_after_seconds': delay, 'bytes': len(text or '')}
            if status != 200 or is_blocked_html(text or '', api):
                return result('unverified', reason='btf_http_%s' % status, **info)
            try:
                payload = json.loads(text)
            except ValueError:
                return result('unverified', reason='btf_not_json', **info)
            names, state = parse_btf_similar(payload, current_item)
            if state == 'invalid':
                return result('unverified', reason='btf_response_invalid', **info)
            valid = True
            if names:
                return result('ok', names, similar_count=len(names.split(' ||| ')), **info)
            return result('not_provided', reason='similar_module_absent', **info)
        except Exception as exc:
            return result('unverified', reason=type(exc).__name__, **info)
        finally:
            self._event(api, 'request_finished', {'route': self.route, 'purpose': 'similar_btf', 'valid': valid,
                                                   'started_at_utc': started_at, **{k: v for k, v in info.items()
                                                                                    if k != 'bytes'}})

    def _event(self, url, event, info):
        parsed = urlparse(url)
        if (event in ('request_finished', 'route_failed') and parsed.path.startswith('/ip/')
                and info.get('valid') is False and info.get('purpose') != 'similar'
                and info.get('failure_kind') != 'verification'):
            self.request_counts['product_request_attempt_failed'] += 1
        path = getattr(self, 'event_path', None)
        if not path:
            return
        query = parse_qs(parsed.query)
        payload = {'event': event, 'path': parsed.path,
                   'page': query.get('page', [None])[0], **info}
        try:
            with open(path, 'a', encoding='utf-8') as output:
                output.write(json.dumps(payload, ensure_ascii=False) + '\n')
                output.flush()
        except OSError as exc:
            print(f'[LAB EVENT ERROR] error={type(exc).__name__}', flush=True)

    def _evidence(self, url, route, body, status, *, payload=None):
        directory = getattr(self, 'evidence_dir', None)
        if not directory:
            return None
        try:
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            text = body if isinstance(body, str) else ''
            if isinstance(payload, dict):
                text = payload.get('html') or ''
            data = extract_next_data(text)
            parsed = urlparse(url)
            query = parse_qs(parsed.query)
            fields = None
            if data and parsed.path.startswith('/search'):
                page = int(query.get('page', ['1'])[0])
                kind = 'bsr' if query.get('sort') == ['best_seller'] else 'main'
                fields = parse_listing_products(data, account_name='Walmart', page_type=kind,
                                                page_number=page, calendar_week=None, batch_id='evidence')
            elif data and parsed.path.startswith('/ip/'):
                fields = parse_detail_product(data, text)
                fields.pop('inline_reviews', None)
                if isinstance(payload, dict):
                    fields['similar_names'] = parse_similar_product_names_from_json_response(payload)
            elif data and parsed.path.startswith('/reviews/'):
                fields = parse_review_page(data, limit=20)
                reviews = fields.pop('reviews', [])
                fields['review_hashes'] = [hashlib.sha256(str(review).encode('utf-8')).hexdigest() for review in reviews]
            title = re.search(r'<title\b[^>]*>(.*?)</title\s*>', text, re.I | re.S)
            safe_query = {key: value for key, value in ((data or {}).get('query') or {}).items()
                          if key in ('q', 'page', 'sort', 'classType', 'conditionGroupCode')}
            evidence = {'format': 'redacted_derived_evidence', 'route': route, 'status': status,
                        'path': parsed.path, 'observed_zip': response_zip(data) if data else None,
                        'body_sha256': hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest(),
                        'title': sanitize_evidence(re.sub(r'<[^>]+>', '', title.group(1)).strip()) if title else None,
                        'query': safe_query, 'fields': sanitize_evidence(fields)}
            target = directory / f'{time.time_ns()}_{uuid.uuid4().hex}.json'
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                json.dump(evidence, output, ensure_ascii=False)
            return target.name
        except Exception as exc:
            self._event(url, 'evidence_failed', {'route': route, 'error': type(exc).__name__})
            return None

    def _clock(self, not_before=None):
        path = Path(tempfile.gettempdir()) / 'walmart_us_lab_request_clock.lock'
        with open(path, 'a+b') as clock:
            while True:
                try:
                    clock.seek(0)
                    msvcrt.locking(clock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            try:
                clock.seek(0)
                try:
                    last = float(clock.read().decode('ascii'))
                except (ValueError, UnicodeError):
                    last = 0
                if not_before is None:
                    time.sleep(max(0, current_spacing() - (time.time() - last)))
                    next_value = time.time()
                else:
                    next_value = max(last, not_before - current_spacing())
                clock.seek(0)
                clock.truncate()
                clock.write(str(next_value).encode('ascii'))
                clock.flush()
            finally:
                clock.seek(0)
                msvcrt.locking(clock.fileno(), msvcrt.LK_UNLCK, 1)

    def _pace(self):
        self._clock()

    @staticmethod
    def _retry_delay(value):
        value = str(value or '').strip()
        if value.isascii() and value.isdecimal():
            return int(value)
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None

    def _honor_retry_after(self, status, value):
        global _block_seen
        if status in (401, 403, 429):
            _block_seen = True
        delay = self._retry_delay(value) if status == 429 else None
        if delay is not None:
            self._clock(not_before=time.time() + delay)
        return delay

    def request_primary(self, url, accept, max_attempts=3, *, expected_recovery_sku=None):
        """Try only the selected lab route; the caller schedules recovery later."""
        attempts = []
        for attempt in range(1, max_attempts + 1):
            if self.route == 'seleniumbase_chrome':
                try:
                    self._ensure_browser()
                except Exception as exc:
                    failure = {'route': self.route, 'attempt': attempt, 'valid': False,
                               'error': type(exc).__name__, 'stage': 'browser_startup'}
                    attempts.append(failure)
                    self._event(url, 'route_failed', failure)
                    continue
            self._pace()
            started_at = datetime.now(timezone.utc).isoformat()
            self._event(url, 'request_started', {'route': self.route, 'attempt': attempt,
                                                  'started_at_utc': started_at})
            try:
                response = self._fetch(url)
                verification = None
                if self.route == 'seleniumbase_chrome':
                    response, verification = self._check_verification(
                        url, response, 'primary', accept=accept, expected_sku=expected_recovery_sku)
                status, final, body = response[:3]
                retry_after = response[3] if len(response) > 3 else None
                delay = self._honor_retry_after(status, retry_after)
                verification_failed = verification and verification != 'cleared'
                blocked = bool(verification_failed) or status in (401, 403, 429) or is_blocked_html(body, final)
                data = extract_next_data(body)
                evidence = self._evidence(url, self.route, body, status)
                valid = (not blocked and (status == 200 or status is None)
                         and bool(final) and bool(data) and (verification == 'cleared' or accept(data, final)))
                attempts.append({'route': self.route, 'attempt': attempt, 'status': status,
                                 'blocked': blocked, 'valid': bool(valid), 'retry_after_seconds': delay,
                                 'started_at_utc': started_at, 'evidence': evidence})
                if verification:
                    attempts[-1]['verification_outcome'] = verification
                if verification_failed:
                    attempts[-1]['failure_kind'] = 'verification'
                self._event(url, 'request_finished', attempts[-1])
                if valid:
                    return {'data': data, 'html': body, 'attempts': attempts, 'final_url': final}
                if blocked:
                    break
            except Exception as exc:
                attempts.append({'route': self.route, 'attempt': attempt,
                                 'error': type(exc).__name__, 'valid': False, 'started_at_utc': started_at})
                self._event(url, 'request_finished', attempts[-1])
        return {'data': None, 'html': '', 'attempts': attempts, 'final_url': None}

    def request_backup(self, url, accept):
        """Run the existing ZenRows static/JS fallback on one recorded failure."""
        attempts = []
        for js in (False, True):
            self._pace()
            started_at = datetime.now(timezone.utc).isoformat()
            route = 'zenrows_js' if js else 'zenrows_static'
            self._event(url, 'request_started', {'route': route, 'started_at_utc': started_at})
            try:
                meta, body = self.backup.fetch_zenrows_html(url, js_render=js)
                delay = self._honor_retry_after(meta.get('status'), meta.get('retry_after'))
                data = extract_next_data(body)
                evidence = self._evidence(url, route, body, meta.get('status'))
                # ZenRows Fetch does not establish the target's final URL here.
                valid = (meta.get('status') == 200 and not meta.get('blocked')
                         and bool(data) and accept(data, None))
                attempts.append({'route': route, 'status': meta.get('status'), 'valid': bool(valid),
                                 'final_url_verified': False, 'retry_after_seconds': delay,
                                 'started_at_utc': started_at, 'evidence': evidence})
                self._event(url, 'request_finished', attempts[-1])
                if valid:
                    return {'data': data, 'html': body, 'attempts': attempts, 'final_url': None}
            except Exception as exc:
                attempts.append({'route': route, 'valid': False, 'error': type(exc).__name__,
                                 'started_at_utc': started_at, 'final_url_verified': False})
                self._event(url, 'request_finished', attempts[-1])
        return {'data': None, 'html': '', 'attempts': attempts, 'final_url': None}

    def request(self, url, accept):
        """Legacy smoke check only; integrated collection calls phases separately."""
        primary = self.request_primary(url, accept)
        if primary['data']:
            return primary
        recovered = self.request_backup(url, accept)
        recovered['attempts'] = primary['attempts'] + recovered['attempts']
        return recovered

    def close(self):
        self._close()
