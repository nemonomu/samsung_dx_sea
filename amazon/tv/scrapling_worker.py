"""Single isolated Scrapling request; stdin/stdout are private process pipes."""
import json
import re
import sys
from urllib.parse import urlsplit

from lxml import html


def asin_from_url(url):
    parsed = urlsplit(url or '')
    if parsed.hostname not in ('amazon.com', 'www.amazon.com'):
        return None
    match = re.search(r'/(?:dp|gp/product)/([a-z0-9]{10})(?:/|$)', parsed.path, re.I)
    return match.group(1).upper() if match else None


def classify(response, expected):
    status = response.status
    raw = response.body
    source = raw.decode('utf8', errors='replace') if isinstance(raw, bytes) else raw
    tree = html.fromstring(source or '<html></html>')
    title = tree.xpath('normalize-space(string(//title))').lower()
    for node in tree.xpath('//script|//style|//noscript'):
        node.drop_tree()
    visible_text = ' '.join(tree.text_content().lower().split())
    if status in (401, 403, 429) or 'robot check' in title or any(s in visible_text for s in (
        'sorry, we just need to make sure', 'enter the characters you see', 'press and hold', 'access denied'
    )) or tree.xpath('//form[contains(translate(@action,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz"),"validatecaptcha")]'):
        return {'status': 'restricted', 'http_status': status}
    if status != 200:
        return {'status': 'http_error', 'http_status': status}
    if asin_from_url(str(response.url)) != expected:
        return {'status': 'identity_mismatch', 'http_status': status}
    product_title = tree.xpath('normalize-space(string(//*[@id="productTitle"]))')
    dom_ids = {v.upper() for v in tree.xpath('//input[@id="ASIN"]/@value') if v}
    canonicals = {asin_from_url(v) for v in tree.xpath('//link[@rel="canonical"]/@href')}
    canonicals.discard(None)
    if not product_title or (dom_ids and dom_ids != {expected}) or (not dom_ids and expected not in canonicals):
        return {'status': 'identity_unverified', 'http_status': status}
    return {'status': 'valid', 'http_status': status, 'html': source}


def main():
    try:
        request = json.load(sys.stdin)
        expected = asin_from_url(request.get('url'))
        if not expected:
            result = {'status': 'invalid_url'}
        else:
            from scrapling.fetchers import Fetcher
            response = Fetcher.get(request['url'], cookies=request.get('cookies') or {},
                impersonate=None, stealthy_headers=False, retries=1, timeout=30)
            result = classify(response, expected)
    except Exception as exc:
        result = {'status': 'request_failed', 'error': type(exc).__name__}
    print('AMAZON_SCRAPLING_RESULT=' + json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()
