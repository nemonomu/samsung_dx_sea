"""Opt-in, manual challenge handling; caller supplies a page identity check.

This module does not operate the challenge or navigate the browser.
"""
import os
import time


def enabled():
    return os.environ.get('AMAZON_MANUAL_CHALLENGE', '').lower() in ('1', 'true', 'yes', 'on')


def is_challenge(title, html):
    title = (title or '').lower()
    html = (html or '').lower()
    return ('robot check' in title or
            'sorry, we just need to make sure' in html or
            'validatecaptcha' in html)


def wait_for_manual_resolution(page, valid_page, notify, timeout=600, interval=2,
                               clock=time.monotonic, sleep=time.sleep):
    """Return True only after the same page object passes caller's validity check.

    Return None when disabled or no recognized challenge, False on timeout or
    inaccessible browser. Notification must not contain cookies or page HTML.
    """
    if not enabled():
        return None
    try:
        if not is_challenge(page.title, page.html):
            return None
    except Exception:
        return False
    try:
        notify('Amazon TV: 본인 확인 화면을 같은 브라우저에서 수동 처리해 주세요.')
    except Exception as exc:
        print(f'[WARNING] Manual challenge notification failed: {type(exc).__name__}', flush=True)
    deadline = clock() + timeout
    while clock() < deadline:
        try:
            if not is_challenge(page.title, page.html) and valid_page(page):
                return True
        except Exception:
            pass
        sleep(min(interval, max(0, deadline - clock())))
    return False
