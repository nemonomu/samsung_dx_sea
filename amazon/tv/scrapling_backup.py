"""Partial same-product HTTP fallback after the existing detail retries."""
import json
import os
import subprocess
import sys
from pathlib import Path

from lxml import html
from amazon.savings import extract_page_savings


def enabled():
    return os.getenv('AMAZON_SCRAPLING_BACKUP', '').strip().lower() in ('1', 'true', 'yes', 'on')


def security_failure(exc):
    message = str(exc).lower()
    return any(term in message for term in ('captcha', 'robot check', 'access denied',
        'security verification', 'http 401', 'http 403', 'http 429'))


def recover_detail(crawler, product):
    """Return verified partial values; caller retains the normal save path."""
    if not enabled():
        return None, 'disabled'
    executable = os.getenv('AMAZON_SCRAPLING_PYTHON') or sys.executable
    try:
        cookies = {row['name']: row['value'] for row in crawler.page.cookies()}
    except Exception:
        return None, 'session_cookies_unavailable'
    if not cookies:
        return None, 'session_cookies_unavailable'
    worker = Path(__file__).with_name('scrapling_worker.py')
    try:
        kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        result = subprocess.run([executable, '-I', str(worker)], input=json.dumps({
            'url': product.get('product_url'), 'cookies': cookies,
        }), text=True, encoding='utf8', capture_output=True, timeout=60, **kwargs)
        if result.returncode != 0:
            return None, f'worker_exit_{result.returncode}'
        prefix = 'AMAZON_SCRAPLING_RESULT='
        line = next((line for line in reversed(result.stdout.splitlines()) if line.startswith(prefix)), None)
        if not line:
            return None, 'worker_no_result'
        response = json.loads(line[len(prefix):])
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return None, f'worker_{type(exc).__name__}'
    if response.get('status') != 'valid':
        return None, response.get('status', 'invalid_response')
    try:
        tree = html.fromstring(response['html'])
        price = crawler.extract_final_sku_price(tree)
        candidates = {
            'final_sku_price': price,
            'original_sku_price': crawler.extract_original_sku_price(tree, 'original_sku_price') if price and '$' in price else None,
            'savings': extract_page_savings(tree),
            'star_rating': crawler.extract_star_rating(tree, 'star_rating'),
            'count_of_star_ratings': crawler.extract_count_of_star_rating(tree, 'count_of_star_ratings'),
            'sku_popularity': crawler.normalize_sku_popularity(crawler.safe_extract_chain(tree, 'sku_popularity')),
            'summarized_review_content': crawler.safe_extract_chain(tree, 'summarized_review_content'),
            'model_year': crawler.extract_model_year(tree),
        }
        for field in ('delivery_availability', 'fastest_delivery'):
            candidates[field] = crawler.extract_delivery_field(tree, field, separator=' ')
        candidates['available_quantity_for_purchase'] = crawler.normalize_available_quantity_for_purchase(
            crawler.safe_extract_chain(tree, 'available_quantity_for_purchase'))
        candidate = dict(product)
        filled = []
        for field, value in candidates.items():
            if candidate.get(field) in (None, '') and value not in (None, ''):
                candidate[field] = value
                filled.append(field)
        if not filled:
            return None, 'no_verified_fields'
        candidate['redirect'] = False
        return candidate, 'partial:' + ','.join(filled)
    except Exception as exc:
        return None, f'extraction_{type(exc).__name__}'
