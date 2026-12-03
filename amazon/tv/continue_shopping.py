"""Handle the ordinary Continue shopping interstitial for TV detail pages."""
import os
import re
import time
import uuid
from urllib.parse import urlsplit

from lxml import html


def _asin(url):
    parsed = urlsplit(url or '')
    if parsed.hostname not in ('amazon.com', 'www.amazon.com'):
        return None
    match = re.search(r'/(?:dp|gp/product)/([a-z0-9]{10})(?:/|$)', parsed.path, re.I)
    return match.group(1).upper() if match else None


def _security_page(source, title):
    tree = html.fromstring(source or '<html></html>')
    for node in tree.xpath('//script|//style|//noscript'):
        node.drop_tree()
    text = ' '.join(tree.text_content().lower().split())
    return ('robot check' in (title or '').lower() or
            any(s in text for s in ('sorry, we just need to make sure',
                'press and hold', 'access denied', 'enter the characters you see')) or
            bool(tree.xpath('//form[contains(translate(@action,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz"),"validatecaptcha")]')))


def _failure(page, capture_dir, reason):
    print(f'[CONTINUE SHOPPING] failure: {reason}', flush=True)
    try:
        os.makedirs(capture_dir, exist_ok=True)
        path = os.path.join(capture_dir, f'continue_failure_{uuid.uuid4().hex}.png')
        page.get_screenshot(path=path)
        if not os.path.isfile(path) or not os.path.getsize(path):
            raise RuntimeError('screenshot file not written')
        print(f'[CONTINUE SHOPPING] screenshot: {path}', flush=True)
    except Exception as exc:
        print(f'[CONTINUE SHOPPING] screenshot failed: {type(exc).__name__}: {exc}', flush=True)


def handle_product_interstitial(page, product_url, capture_dir, timeout=15):
    """None: not present; True: clicked and exact PDP verified; False: failed."""
    try:
        state = page.run_js('''
            return [...document.querySelectorAll('button')].filter(e =>
                e.textContent.trim().replace(/\\s+/g, ' ') === 'Continue shopping' &&
                e.getClientRects().length && getComputedStyle(e).visibility === 'visible'
            ).length;
        ''')
        if not state:
            return None
        print('[CONTINUE SHOPPING] visible button detected', flush=True)
        if state != 1:
            raise RuntimeError('multiple visible matching buttons')
        if _security_page(page.html, page.title):
            raise RuntimeError('security verification or access restriction detected; no click')
        expected = _asin(product_url)
        if not expected or urlsplit(page.url).hostname not in ('amazon.com', 'www.amazon.com'):
            raise RuntimeError('unverified Amazon host or expected product ID')
        button = page.ele("xpath://button[normalize-space(.)='Continue shopping']", timeout=2)
        if not button:
            raise RuntimeError('visible button could not be located')
        if button.click() is False:
            raise RuntimeError('button click was rejected')
        print(f'[CONTINUE SHOPPING] click sent; verifying product {expected}', flush=True)
        deadline = time.monotonic() + timeout
        reason = 'product page did not become ready'
        while time.monotonic() < deadline:
            try:
                source = page.html
                if _security_page(source, page.title):
                    reason = 'security verification or access restriction after click'
                    break
                actual = _asin(page.url)
                if actual and actual != expected:
                    reason = f'product ID mismatch: expected={expected} actual={actual}'
                    break
                tree = html.fromstring(source)
                title = tree.xpath('normalize-space(string(//*[@id="productTitle"]))')
                if actual == expected and title:
                    print(f'[CONTINUE SHOPPING] product verified: {expected}', flush=True)
                    return True
            except Exception as exc:
                reason = f'page read failed: {type(exc).__name__}'
            time.sleep(0.5)
        raise RuntimeError(reason)
    except Exception as exc:
        _failure(page, capture_dir, str(exc))
        return False
