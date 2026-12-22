"""Identify the Walmart human-verification page from top-level markup."""
import re
from html import unescape
from urllib.parse import urlsplit


_TITLE = re.compile(r'<title\b[^>]*>([^<]*)</title\s*>', re.I)
_NON_MARKUP = re.compile(r'<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>', re.I | re.S)
_WIDGET = re.compile(r'<[a-z][^<>]*\s+id\s*=\s*(["\'])px-captcha\1', re.I)
_PROMPT = re.compile(r'\bpress\s*(?:&|and)\s*hold\b', re.I)


def is_verification_page(html, url):
    # The iframe contents may be absent from the saved or live top-level DOM.
    if not html or 'px-captcha' not in html.lower():
        return False
    markup = _NON_MARKUP.sub('', html)
    if not _WIDGET.search(markup):
        return False
    title = _TITLE.search(markup)
    if title and unescape(title[1]).strip().lower().rstrip('?').strip() == 'robot or human':
        return True
    if urlsplit(url or '').path.rstrip('/').lower() != '/blocked':
        return False
    visible_text = unescape(re.sub(r'<[^>]*>', ' ', markup))
    return bool(_PROMPT.search(visible_text))
