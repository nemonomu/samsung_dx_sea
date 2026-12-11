"""Handle the ordinary Continue shopping interstitial for TV detail pages."""
import os
import re
import time
import uuid
from urllib.parse import urlsplit

from lxml import html
from DrissionPage.errors import BrowserConnectError, ContextLostError, PageDisconnectedError
from selenium.common.exceptions import WebDriverException


class ContinueShoppingRetry(RuntimeError):
    """The ordinary interstitial failed and the existing product retry may run."""


class ContinueShoppingBlocked(RuntimeError):
    """The screen requires a security check and must not be operated."""


# Amazon "Check the box to continue." page (/checkpoint/continue):
#   <input type="checkbox" id="continueCheck"> labelled "I am human" + a Continue shopping button.
HUMAN_CHECKPOINT_MAX_ATTEMPTS = 5
_human_form_logged = False

# -1: security screen (no click), -2: human checkpoint (button marked), n>=0: visible Continue buttons.
_DETECT_JS = r'''
    if (document.querySelector('form[action*="validatecaptcha" i]') ||
        /robot check|access denied/i.test(document.title)) return -1;
    const humanLabel = text => /^i(?:['’]m| am)\s+human$/i.test((text || '').trim());
    const visible = e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible';
    const continueText = e => (e.tagName === 'INPUT' ? e.value : e.textContent).trim().replace(/\s+/g, ' ');
    const amazonBox = document.getElementById('continueCheck');
    if (amazonBox && amazonBox.type === 'checkbox' &&
        [...(amazonBox.labels || [])].some(label => label.getClientRects().length && humanLabel(label.textContent))) {
        const humanMatches = [...document.querySelectorAll('button, input[type=submit]')].filter(e =>
            continueText(e) === 'Continue shopping' && visible(e));
        if (humanMatches.length !== 1) return -1;
        humanMatches[0].setAttribute('data-continue-recovery', arguments[0]);
        return -2;
    }
    if (document.querySelector('form[action*="/checkpoint/validate"]')) return -1;
    const humanCheckbox = [...document.querySelectorAll('input[type=checkbox], [role=checkbox]')].some(e =>
        (e.getClientRects().length && (humanLabel(e.getAttribute('aria-label')) || humanLabel(e.textContent))) ||
        [...(e.labels || [])].some(label => label.getClientRects().length && humanLabel(label.textContent))
    );
    if (humanCheckbox) return -1;
    const matches = [...document.querySelectorAll('button')].filter(e =>
        e.textContent.trim().replace(/\s+/g, ' ') === 'Continue shopping' && visible(e)
    );
    if (matches.length === 1) matches[0].setAttribute('data-continue-recovery', arguments[0]);
    return matches.length;
'''
_CHECKED_JS = "const c = document.getElementById('continueCheck'); return c ? c.checked : null;"


def _asin(url):
    parsed = urlsplit(url or '')
    if parsed.hostname not in ('amazon.com', 'www.amazon.com'):
        return None
    match = re.search(r'/(?:dp|gp/product)/([a-z0-9]{10})(?:/|$)', parsed.path, re.I)
    return match.group(1).upper() if match else None


def _human_checkpoint(tree):
    """Amazon 'Check the box to continue' page: #continueCheck checkbox plus a Continue shopping button."""
    return bool(tree.xpath('//input[@id="continueCheck" and @type="checkbox"]') and tree.xpath(
        '//button[normalize-space(.)="Continue shopping"] | '
        '//input[@type="submit" and normalize-space(@value)="Continue shopping"]'))


def _security_page(source, title, allow_human_checkpoint=False):
    """Security screens are never operated. With allow_human_checkpoint, the
    /checkpoint/validate form of the 'I am human' page alone is not treated as one."""
    tree = html.fromstring(source or '<html></html>')
    for node in tree.xpath('//script|//style|//noscript'):
        node.drop_tree()
    text = ' '.join(tree.text_content().lower().split())
    if ('robot check' in (title or '').lower() or
            any(s in text for s in ('sorry, we just need to make sure',
                'press and hold', 'access denied', 'enter the characters you see')) or
            tree.xpath('//form[contains(translate(@action, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", '
                       '"abcdefghijklmnopqrstuvwxyz"), "validatecaptcha")]')):
        return True
    if tree.xpath('//form[contains(@action, "/checkpoint/validate")]'):
        return not (allow_human_checkpoint and _human_checkpoint(tree))
    return False


def _human_form_summary(source):
    """Field types and names of the checkpoint form; values and query strings are never included."""
    tree = html.fromstring(source or '<html></html>')
    forms = tree.xpath('//input[@id="continueCheck"]/ancestor::form[1]')
    if not forms:
        return 'no form'
    form = forms[0]
    action = (form.get('action') or '').split('?')[0].split('#')[0]
    method = (form.get('method') or 'get').lower()
    fields = [f"{(el.get('type') or el.tag).lower()}:{el.get('name') or el.get('id') or ''}"
              for el in form.xpath('.//input|.//button|.//select|.//textarea')]
    return f"action={action} method={method} inputs=[{', '.join(fields)}]"


def _log_human_form_once(page):
    global _human_form_logged
    if _human_form_logged:
        return
    _human_form_logged = True
    try:
        print(f'[CONTINUE SHOPPING] human checkpoint form: {_human_form_summary(page.html)}', flush=True)
    except Exception as exc:
        print(f'[CONTINUE SHOPPING] human checkpoint form log failed: {type(exc).__name__}', flush=True)


def _ensure_human_box_checked(page):
    """Click the checkbox only while unchecked: clicking a checked box would uncheck it."""
    if page.run_js(_CHECKED_JS) is True:
        print('[CONTINUE SHOPPING] checkbox already checked', flush=True)
        return
    for selector in ('css:#continueCheck', 'css:label[for="continueCheck"]'):
        box = page.ele(selector, timeout=2)
        if not box:
            continue
        try:
            box.click()
        except Exception as exc:
            raise ContinueShoppingRetry(f'checkbox click failed: {type(exc).__name__}: {exc}') from exc
        time.sleep(1)
        checked = page.run_js(_CHECKED_JS)
        print(f'[CONTINUE SHOPPING] checkbox clicked → checked={checked}', flush=True)
        if checked is True:
            return
    raise ContinueShoppingRetry('human checkbox did not become checked')


def _await_after_human_click(page, expected, marker, timeout):
    """True: exact product ready. False: a human checkpoint is shown again or did not change."""
    deadline = time.monotonic() + timeout
    reason = 'product page did not become ready'
    context_error = None
    checkpoint_seen = False
    while time.monotonic() < deadline:
        try:
            source, title, url = page.html, page.title, page.url
            security = _security_page(source, title, allow_human_checkpoint=True)
            tree = html.fromstring(source or '<html></html>')
        except ContextLostError as exc:
            # A normal navigation can briefly invalidate the previous DOM.
            context_error = exc
            time.sleep(0.5)
            continue
        except (BrowserConnectError, PageDisconnectedError, WebDriverException, TimeoutError):
            raise
        except Exception as exc:
            reason = f'page read failed: {type(exc).__name__}'
            time.sleep(0.5)
            continue
        context_error = None
        if security:
            raise ContinueShoppingBlocked('security verification or access restriction after click')
        actual = _asin(url)
        if actual and actual != expected:
            raise RuntimeError(f'product ID mismatch: expected={expected} actual={actual}')
        if actual == expected and tree.xpath('normalize-space(string(//*[@id="productTitle"]))'):
            print(f'[CONTINUE SHOPPING] product verified: {expected}', flush=True)
            return True
        checkpoint_seen = _human_checkpoint(tree)
        if checkpoint_seen and not tree.xpath(f'//*[@data-continue-recovery="{marker}"]'):
            print('[CONTINUE SHOPPING] human checkpoint shown again', flush=True)
            return False
        time.sleep(0.5)
    if context_error is not None:
        raise context_error
    if checkpoint_seen:
        print('[CONTINUE SHOPPING] human checkpoint did not change after click', flush=True)
        return False
    raise ContinueShoppingRetry(reason)


def _pass_human_checkpoint(page, product_url, marker, timeout, max_attempts):
    """Check 'I am human', press Continue shopping, and verify the exact product; repeat if shown again."""
    expected = _asin(product_url)
    if not expected or urlsplit(page.url).hostname not in ('amazon.com', 'www.amazon.com'):
        raise RuntimeError('unverified Amazon host or expected product ID')
    _log_human_form_once(page)
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            marker = uuid.uuid4().hex
            state = page.run_js(_DETECT_JS, marker)
            if state == -1:
                raise ContinueShoppingBlocked(f'human verification or access restriction for {expected}')
            if state != -2:
                raise ContinueShoppingRetry('page changed unexpectedly after human checkpoint')
        if _security_page(page.html, page.title, allow_human_checkpoint=True):
            raise ContinueShoppingBlocked('security verification or access restriction detected; no click')
        print(f'[CONTINUE SHOPPING] human checkpoint ({attempt}/{max_attempts}): {expected}', flush=True)
        _ensure_human_box_checked(page)
        button = page.ele(f'css:[data-continue-recovery="{marker}"]', timeout=2)
        if not button:
            raise RuntimeError('visible button could not be located')
        try:
            clicked = button.click()
        except Exception as exc:
            raise ContinueShoppingRetry(f'button click failed: {type(exc).__name__}: {exc}') from exc
        if clicked is False:
            raise ContinueShoppingRetry('button click was rejected')
        print(f'[CONTINUE SHOPPING] click sent; verifying product {expected}', flush=True)
        if _await_after_human_click(page, expected, marker, timeout):
            return True
    raise ContinueShoppingBlocked(f'human checkpoint persisted after {max_attempts} attempts for {expected}')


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


def handle_product_interstitial(page, product_url, capture_dir, timeout=15,
                                human_attempts=HUMAN_CHECKPOINT_MAX_ATTEMPTS):
    """None: not present; True: clicked and exact PDP verified; False: failed.

    The 'I am human' checkpoint (#continueCheck) is checked and passed, up to human_attempts times.
    Other human-verification and security screens are never operated (ContinueShoppingBlocked).
    """
    try:
        marker = uuid.uuid4().hex
        state = page.run_js(_DETECT_JS, marker)
        if state == -1:
            raise ContinueShoppingBlocked(f'human verification or access restriction for {_asin(product_url)}')
        if state == -2:
            return _pass_human_checkpoint(page, product_url, marker, timeout, human_attempts)
        if not state:
            return None
        print('[CONTINUE SHOPPING] visible button detected', flush=True)
        if state != 1:
            raise RuntimeError('multiple visible matching buttons')
        if _security_page(page.html, page.title):
            raise ContinueShoppingBlocked('security verification or access restriction detected; no click')
        expected = _asin(product_url)
        if not expected or urlsplit(page.url).hostname not in ('amazon.com', 'www.amazon.com'):
            raise RuntimeError('unverified Amazon host or expected product ID')
        button = page.ele(f'css:button[data-continue-recovery="{marker}"]', timeout=2)
        if not button:
            raise RuntimeError('visible button could not be located')
        try:
            clicked = button.click()
        except Exception as exc:
            raise ContinueShoppingRetry(f'button click failed: {type(exc).__name__}: {exc}') from exc
        if clicked is False:
            raise ContinueShoppingRetry('button click was rejected')
        print(f'[CONTINUE SHOPPING] click sent; verifying product {expected}', flush=True)
        deadline = time.monotonic() + timeout
        reason = 'product page did not become ready'
        context_error = None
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
                context_error = None
            except ContextLostError as exc:
                # A normal navigation can briefly invalidate the previous DOM.
                context_error = exc
            except (BrowserConnectError, PageDisconnectedError,
                    WebDriverException, TimeoutError):
                raise
            except Exception as exc:
                reason = f'page read failed: {type(exc).__name__}'
            time.sleep(0.5)
        if reason.startswith('security verification'):
            raise ContinueShoppingBlocked(reason)
        if reason.startswith('product ID mismatch'):
            raise RuntimeError(reason)
        if context_error is not None:
            raise context_error
        raise ContinueShoppingRetry(reason)
    except Exception as exc:
        _failure(page, capture_dir, str(exc))
        if isinstance(exc, (ContinueShoppingRetry, ContinueShoppingBlocked, BrowserConnectError,
                            ContextLostError, PageDisconnectedError, WebDriverException, TimeoutError)):
            raise
        return False
