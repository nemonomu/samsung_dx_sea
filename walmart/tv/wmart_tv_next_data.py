"""Walmart TV __NEXT_DATA__ HTTP helpers."""

import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from html import unescape as html_unescape
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

import requests
from lxml import html as lxml_html

WALMART_BASE_URL = "https://www.walmart.com"
ZENROWS_API_URL = "https://api.zenrows.com/v1/"
WALMART_ZIP = "11581"
WALMART_STORE = "5293"
WALMART_LOCATION_START_URL = "https://www.walmart.com/search?q=TV"
# shortcut: enable after the complete 11581 product-detail flow is verified.
_WALMART_LOCATION_FLOW_VERIFIED = False
PRODUCT_SCOPE_QUERY_KEYS = ("conditionGroupCode", "classType")
HTTP_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "cache-control": "no-cache",
    "pragma": "no-cache",
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "none",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
}


def _transport_log(url, route, elapsed, status, reason, next_route, success=False, error_class=None, event="result", budget_s=None):
    parsed = urlparse(url)
    item = item_id_from_url(url)
    path = (("/reviews/product/" if parsed.path.startswith("/reviews/") else "/ip/") + item
            if item else "/search" if parsed.path == "/search" else "other")
    page = parse_qs(parsed.query).get("page", ["1"])[0] if path.startswith("/reviews/") or path == "/search" else None
    page = int(page) if page and page.isascii() and page.isdigit() and len(page) < 7 else None
    status = status if isinstance(status, int) and not isinstance(status, bool) else None
    error_class = error_class if isinstance(error_class, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", error_class) else None
    sys.stdout.write(
        f"walmart_transport timestamp={datetime.now(timezone.utc).isoformat()} event={event} "
        f"route={route} path={path} page={page} elapsed_ms={int(elapsed * 1000)} "
        f"status={status} reason={reason} next={next_route} selected={success} error_class={error_class}"
        f"{f' budget_s={budget_s}' if budget_s is not None else ''}\n"
    )


def collapse_ws(value):
    if value in (None, ""):
        return None
    text = " ".join(str(value).split())
    return text or None


def normalize_int(value):
    if value in (None, ""):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).replace(",", "").replace("+", "").strip()
    match = re.search(r"(\d+(?:\.\d+)?)\s*([KkMm])?", text)
    if not match:
        return None
    number = float(match.group(1))
    suffix = (match.group(2) or "").upper()
    if suffix == "K":
        number *= 1000
    elif suffix == "M":
        number *= 1000000
    return int(number)


def normalize_count_text(value):
    count = normalize_int(value)
    return str(count) if count is not None else None


def format_count_text(value):
    count = normalize_int(value)
    return f"{count:,}" if count is not None else None


def format_money(value):
    if value in (None, ""):
        return None
    if isinstance(value, str):
        text = collapse_ws(value)
        if not text:
            return None
        if "$" in text:
            return text.replace("Now ", "").strip()
        try:
            value = float(text.replace(",", ""))
        except ValueError:
            return None
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return None


def format_star_rating(value):
    text = collapse_ws(value)
    if not text:
        return None
    if text.lower() == "no ratings yet":
        return "No ratings yet"
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return text
    try:
        return f"{float(match.group(0)):.1f}"
    except (TypeError, ValueError):
        return text


def parse_visible_rating_summary_from_html(html_text):
    if not html_text:
        return None, None
    try:
        tree = lxml_html.fromstring(html_text)
    except Exception:
        return None, None

    values = tree.xpath("//div[@data-testid='reviews-and-ratings']//div[@role='group']/@aria-label")
    for value in values:
        text = collapse_ws(value)
        match = re.search(
            r"(\d+(?:\.\d+)?)\s+out\s+of\s+5\s+stars?\s+rating[,\s]*([\d,]+)\s+ratings?",
            text,
            re.I,
        )
        if match:
            return format_star_rating(match.group(1)), format_count_text(match.group(2))
        match = re.search(
            r"(\d+(?:\.\d+)?)\s+stars?\s+out\s+of\s+([\d,]+)\s+reviews?",
            text,
            re.I,
        )
        if match:
            return format_star_rating(match.group(1)), format_count_text(match.group(2))

    if tree.xpath("//div[@data-testid='reviews-and-ratings']//span[contains(., 'No ratings yet')]"):
        return "No ratings yet", "0"
    return None, None


def item_id_from_url(url):
    if not url:
        return None
    for pattern in (r"/ip/(?:[^/?]+/)?(\d+)", r"%2F(\d+)%3F", r"/(\d+)(?:\?|$)"):
        match = re.search(pattern, str(url))
        if match:
            return match.group(1)
    return None


def absolute_walmart_url(url):
    if not url:
        return None
    text = str(url).strip()
    if text.startswith(("http://", "https://")):
        return text
    return urljoin(WALMART_BASE_URL, text)


def product_scope_query_params(source_url):
    if not source_url:
        return {}
    canonical_keys = {key.lower(): key for key in PRODUCT_SCOPE_QUERY_KEYS}
    params = {}
    for key, value in parse_qsl(urlparse(str(source_url)).query, keep_blank_values=False):
        canonical_key = canonical_keys.get(key.lower())
        if canonical_key and value and canonical_key not in params:
            params[canonical_key] = value
    return params


def _build_scoped_url(base_url, source_url=None, extra_params=None):
    params = list(product_scope_query_params(source_url).items())
    params.extend(extra_params or [])
    return f"{base_url}?{urlencode(params)}" if params else base_url


def build_item_url(item, source_url=None):
    if not item:
        return None
    return _build_scoped_url(f"{WALMART_BASE_URL}/ip/{item}", source_url)


def build_review_url(item, page_number=1, source_url=None):
    if not item:
        return None
    page_number = max(1, int(page_number or 1))
    extra_params = [("page", str(page_number))] if page_number > 1 else []
    return _build_scoped_url(
        f"{WALMART_BASE_URL}/reviews/product/{item}",
        source_url,
        extra_params,
    )


def review_response_scope_error(next_data, item, source_url=None):
    query = (next_data or {}).get("query")
    if not isinstance(query, dict):
        return "review response query missing"

    response_item = collapse_ws(query.get("id"))
    if not response_item:
        return "review response item missing"
    if item and response_item != str(item):
        return f"review response item mismatch: expected={item}, actual={response_item}"

    for key, expected in product_scope_query_params(source_url).items():
        actual = collapse_ws(query.get(key))
        if actual != expected:
            return f"review response scope mismatch: {key} expected={expected}, actual={actual or '-'}"
    return None


def build_listing_url(url_template, page_number, page_type=None):
    url = (url_template or "").replace("{page}", str(page_number))
    if page_type == "bsr" and int(page_number) == 1:
        url = url.replace("&page=1", "").replace("?page=1&", "?")
    return url


def is_explicit_block_page(html_text, final_url=None):
    return (
        urlparse(final_url or '').path.lower().rstrip('/') == '/blocked'
        or bool(re.search(
            r'<title\b[^>]*>\s*(?:robot or human\s*\??|(?:403\s+)?(?:access denied|request blocked|forbidden)'
            r'|(?:429\s+)?too many requests)\s*</title\s*>',
            html_text or '', re.I,
        ))
    )


def is_blocked_html(html_text, final_url=None):
    lower = (html_text or "").lower()
    final_lower = (final_url or "").lower()
    return (
        is_explicit_block_page(html_text, final_url)
        or "/blocked" in final_lower
        or "robot or human" in lower
        or "px-captcha" in lower
        or "validatecaptcha" in lower
        or ("captcha.js" in lower and "blocked?url=" in lower)
    )


def extract_next_data(html_text):
    if not html_text:
        return None
    match = re.search(r"<script[^>]+id=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>", html_text, flags=re.S)
    if not match:
        return None
    try:
        return json.loads(html_unescape(match.group(1)))
    except Exception:
        return None


def get_initial_data(next_data):
    initial_data = next_data
    for key in ("props", "pageProps", "initialData"):
        if not isinstance(initial_data, dict):
            return {}
        initial_data = initial_data.get(key)
    if not isinstance(initial_data, dict):
        return {}
    nested_data = initial_data.get("data")
    return nested_data if isinstance(nested_data, dict) and nested_data else initial_data


def response_zip(next_data):
    data = get_initial_data(next_data)
    initial = next_data
    for key in ("props", "pageProps", "initialData"):
        initial = initial.get(key) if isinstance(initial, dict) else None
    if not isinstance(initial, dict):
        initial = {}
    def location(node, *keys):
        for key in keys:
            if not isinstance(node, dict):
                return None
            node = node.get(key)
        return node
    locations = [location(root, *path) for root in (initial, data) for path in (
        ("pageMetadata", "location"),
        ("contentLayout", "pageMetadata", "location"),
        ("product", "location"),
    )]
    values = {str(location.get("postalCode")) for location in locations
              if isinstance(location, dict) and location.get("postalCode")}
    return values.pop() if len(values) == 1 else None


def _location_path_matches(next_data, path, expected=WALMART_ZIP, required=True):
    initial = next_data
    for key in ("props", "pageProps", "initialData"):
        initial = initial.get(key) if isinstance(initial, dict) else None
    values = set()
    for root in (initial, get_initial_data(next_data)):
        value = root
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if value not in (None, ""):
            values.add(str(value))
    return values == {str(expected)} or (not required and not values)


def _detail_location_confirmed(next_data):
    return (response_zip(next_data) == WALMART_ZIP
            and _location_path_matches(next_data, ("product", "location", "postalCode"))
            and _location_path_matches(next_data, ("contentLayout", "pageMetadata", "location", "postalCode"))
            and _location_path_matches(next_data, ("product", "location", "intent"), "SHIPPING")
            and _location_path_matches(next_data, ("contentLayout", "pageMetadata", "location", "intent"), "SHIPPING")
            and _location_path_matches(next_data, ("contentLayout", "pageMetadata", "location", "storeId"), WALMART_STORE))


def _search_location_confirmed(next_data):
    fields = (("postalCode", WALMART_ZIP), ("intent", "SHIPPING"), ("storeId", WALMART_STORE))
    return (response_zip(next_data) == WALMART_ZIP
            and all(_location_path_matches(next_data, ("pageMetadata", "location", key), value)
                    and _location_path_matches(next_data, ("contentLayout", "pageMetadata", "location", key), value, required=False)
                    for key, value in fields))


def _response_location_confirmed(url, next_data):
    path = urlparse(url).path
    if path.startswith('/ip/'):
        return _detail_location_confirmed(next_data)
    if path.rstrip('/') == '/search':
        return _search_location_confirmed(next_data)
    return response_zip(next_data) == WALMART_ZIP


def walmart_location_instructions(url):
    instructions = [
        {"evaluate": "sessionStorage.removeItem('__walmart_verified_search_zip')"},
        {"wait_for": 'button[data-automation-id="fulfillment-banner"]'},
        {"click": 'button[data-automation-id="fulfillment-banner"]'},
        {"wait": 1500},
        {"evaluate": "(() => {const b=[...document.querySelectorAll('[role=dialog] button')].find(x=>/Supercenter| Store/.test(x.innerText)); if(!b)throw Error('store picker not found'); b.click()})()"},
        {"wait_for": 'input[name="zipCodeOrCityState"]'},
        {"fill": ['input[name="zipCodeOrCityState"]', WALMART_ZIP]},
        {"wait": 4000},
        {"evaluate": "(() => {const e=[...document.querySelectorAll('label[data-automation-id=pickup-store]')].find(x=>x.innerText.includes('Valley Stream')); if(!e)throw Error('store not found');e.click()})()"},
        {"wait": 1500},
        {"evaluate": "(() => {const b=[...document.querySelectorAll('[role=dialog] button')].find(x=>x.innerText.trim()==='Save');if(!b)throw Error('save not found');b.click()})()"},
        {"wait": 4000},
        {"evaluate": "(() => {const buttons=[...document.querySelectorAll('[role=dialog] button[aria-label=Shipping]')];if(!buttons.some(x=>x.getClientRects().length)){const banner=document.querySelector('button[data-automation-id=fulfillment-banner]');if(!banner)throw Error('banner not found');banner.click()}})()"},
        {"wait_for": '[role="dialog"] button[aria-label="Shipping"]'},
        {"wait": 1000},
        {"evaluate": "(() => {const b=[...document.querySelectorAll('[role=dialog] button[aria-label=Shipping]')].find(x=>x.getClientRects().length);if(!b)throw Error('visible Shipping button not found');b.click()})()"},
        {"wait": 3000},
        {"evaluate": "location.reload()"},
        {"wait": 5000},
        {"evaluate": "(() => {if(location.pathname!=='/search'||new URLSearchParams(location.search).get('q')!=='TV')throw Error('search URL not confirmed');const e=document.getElementById('__NEXT_DATA__');if(!e)throw Error('search data missing');const n=JSON.parse(e.textContent);const d=n?.props?.pageProps?.initialData;const s=d?.data?.searchResult??d?.searchResult;if(n?.query?.q!=='TV'||!Array.isArray(s?.itemStacks))throw Error('search data not confirmed');const a=[d?.pageMetadata?.location,d?.data?.pageMetadata?.location],b=[d?.contentLayout?.pageMetadata?.location,d?.data?.contentLayout?.pageMetadata?.location];for(const [k,v] of [['postalCode','11581'],['intent','SHIPPING'],['storeId','5293']]){const x=a.map(o=>o?.[k]).filter(x=>x!=null&&x!=='');const y=b.map(o=>o?.[k]).filter(x=>x!=null&&x!=='');if(!x.length||[...x,...y].some(x=>String(x)!==v))throw Error('search ZIP not confirmed')}sessionStorage.setItem('__walmart_verified_search_zip','11581')})()"},
    ]
    if url != WALMART_LOCATION_START_URL:
        instructions.extend([{"evaluate": "location.href=" + json.dumps(url)}, {"wait": 6000}])
    instructions.append({"evaluate": "(() => {const z=sessionStorage.getItem('__walmart_verified_search_zip');if(z!=='11581')throw Error('search ZIP marker missing');document.documentElement.setAttribute('data-walmart-search-zip',z);document.documentElement.setAttribute('data-walmart-final-url',location.href)})()"})
    return instructions


def read_zenrows_api_key(config_path=None):
    env_key = os.getenv("ZENROWS_API_KEY", "").strip()
    if env_key:
        return env_key
    if config_path is None:
        config_path = Path(__file__).resolve().parents[1] / "config.py"
    try:
        text = Path(config_path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = re.search(r"^\s*ZENROWS_API_KEY\s*=\s*[\"']?([^\"'\s#]+)", text, re.M)
    return match.group(1) if match else None


# 통합: 별도 Walmart 작업본의 리뷰 직접 요청 상태를 본 수집기에서 공유한다.
class ReviewDirectGate:
    """Share direct-review availability across one batch's workers."""

    failure_limit = 5
    cooldown_seconds = 60

    def __init__(self):
        self._lock = threading.Lock()
        self._failed_items = set()
        self._resume_at = None
        self._probe_active = False
        self._generation = 0
        self._disabled = False

    def start(self):
        with self._lock:
            if self._disabled or self._probe_active:
                return None
            probe = self._resume_at is not None
            if probe and time.monotonic() < self._resume_at:
                return None
            self._probe_active = probe
            return self._generation, probe

    def _pause(self, seconds):
        resume_at = time.monotonic() + seconds
        self._resume_at = max(self._resume_at or resume_at, resume_at)
        self._generation += 1
        self._probe_active = False
        self._failed_items.clear()

    def _retry_delay(self, value):
        value = (value or '').strip()
        if value.isascii() and value.isdecimal():
            return float(value)
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return self.cooldown_seconds
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())

    def finish(self, ticket, item, meta, *, accepted):
        generation, probe = ticket
        status = meta.get('status')
        with self._lock:
            if self._disabled:
                return
            if status == 429:
                self._pause(self._retry_delay(meta.get('retry_after')))
                return
            if meta.get('blocked') or status in (401, 403):
                self._disabled = True
                return
            if generation != self._generation:
                return
            if probe:
                if accepted:
                    self._resume_at = None
                    self._probe_active = False
                else:
                    self._pause(self.cooldown_seconds)
                return
            if (
                isinstance(status, int) and 500 <= status < 600
                or meta.get('error_class') in ('Timeout', 'ConnectTimeout', 'ReadTimeout', 'ConnectionError')
            ):
                self._failed_items.add(item)
                if len(self._failed_items) >= self.failure_limit:
                    self._pause(self.cooldown_seconds)
            else:
                self._failed_items.clear()


class WalmartNextDataClient:
    _location_lock = threading.Lock()
    _location_failures = 0
    _location_retry_after = 0

    def __init__(
        self,
        timeout=30,
        zenrows_timeout=120,
        config_path=None,
        direct_enabled=True,
        renderer=None,
    ):
        self.timeout = timeout
        self.zenrows_timeout = zenrows_timeout
        self.config_path = config_path
        self.direct_enabled = bool(direct_enabled)
        self.session = requests.Session()
        self.zenrows_api_key = None
        self.renderer = renderer
        self._rendered_pages = {}

    def fetch_direct_html(self, url, retries=1, *, timeout=None):
        last_meta = None
        last_html = ""
        for attempt in range(1, retries + 2):
            started = time.time()
            meta = {"source": "direct", "url": url, "status": None, "final_url": None, "elapsed_sec": None, "html_len": 0, "blocked": False, "error": None, "attempt": attempt}
            try:
                response = self.session.get(
                    url, headers=HTTP_HEADERS,
                    timeout=self.timeout if timeout is None else timeout,
                    allow_redirects=True,
                )
                html_text = response.text or ""
                meta.update({"status": response.status_code, "final_url": response.url, "elapsed_sec": round(time.time() - started, 2), "html_len": len(html_text), "blocked": is_blocked_html(html_text, response.url)})
                if response.status_code == 429:
                    meta["retry_after"] = getattr(response, "headers", {}).get("Retry-After")
                last_meta, last_html = meta, html_text
                if response.status_code == 200 or meta["blocked"] or response.status_code in (401, 403, 429):
                    return meta, html_text
                self.session = requests.Session()
            except Exception as exc:
                meta.update({"elapsed_sec": round(time.time() - started, 2), "error": type(exc).__name__, "error_class": type(exc).__name__})
                last_meta, last_html = meta, ""
                self.session = requests.Session()
            if attempt <= retries:
                _transport_log(url, "direct", time.time() - started, meta["status"],
                               "blocked" if meta["blocked"] else ("request_error" if meta.get("error_class") else "http_status"),
                               "direct_retry", error_class=meta.get("error_class"), event="retry")
        return last_meta, last_html

    def fetch_zenrows_html(self, url, js_render=False):
        location_error = None
        if js_render and not urlparse(url).path.startswith("/reviews/"):
            meta, payload = self.fetch_with_location(url)
            if isinstance(payload, dict):
                meta["source"] = "zenrows_js"
                return meta, payload.get("html", "")
            location_error = meta.get("error") or "location setup failed"
            print(f"[LOCATION WARNING] Walmart: {location_error}; using existing JS route")
        if not self.zenrows_api_key:
            self.zenrows_api_key = read_zenrows_api_key(self.config_path)
        started = time.time()
        meta = {"source": "zenrows_js" if js_render else "zenrows_static", "url": url, "status": None, "final_url": None, "elapsed_sec": None, "html_len": 0, "blocked": False, "error": None}
        if not self.zenrows_api_key:
            meta["error"] = "ZENROWS_API_KEY not found"
            return meta, ""
        params = {"apikey": self.zenrows_api_key, "url": url, "premium_proxy": "true", "proxy_country": "us", "original_status": "true", "allowed_status_codes": "200,301,302,403,404,500,503"}
        if js_render:
            params.update({"js_render": "true", "wait": "3000"})
        try:
            _transport_log(url, meta["source"], 0, None, "request_started", "response", event="request")
            response = requests.get(ZENROWS_API_URL, params=params, timeout=self.zenrows_timeout)
            html_text = response.text or ""
            meta.update({"status": response.status_code, "final_url": url, "elapsed_sec": round(time.time() - started, 2), "html_len": len(html_text), "blocked": is_blocked_html(html_text, response.url)})
            if response.status_code == 429:
                meta["retry_after"] = getattr(response, "headers", {}).get("Retry-After")
            if location_error:
                meta["error"] = location_error
            return meta, html_text
        except Exception as exc:
            meta.update({"elapsed_sec": round(time.time() - started, 2), "error": type(exc).__name__, "error_class": type(exc).__name__})
            return meta, ""

    def fetch_zenrows_json_response(self, url, wait_ms=6000, set_location=False):
        if not self.zenrows_api_key:
            self.zenrows_api_key = read_zenrows_api_key(self.config_path)
        started = time.time()
        meta = {
            "source": "zenrows_json",
            "url": url,
            "status": None,
            "final_url": None,
            "elapsed_sec": None,
            "html_len": 0,
            "blocked": False,
            "error": None,
            "xhr_count": 0,
        }
        if not self.zenrows_api_key:
            meta["error"] = "ZENROWS_API_KEY not found"
            return meta, None
        try:
            wait_ms = max(0, int(wait_ms or 0))
        except (TypeError, ValueError):
            wait_ms = 6000
        params = {
            "apikey": self.zenrows_api_key,
            "url": url,
            "premium_proxy": "true",
            "proxy_country": "us",
            "js_render": "true",
            "json_response": "true",
            "wait": str(wait_ms),
        }
        if set_location:
            if urlparse(url).hostname != "www.walmart.com":
                meta["error"] = "invalid Walmart URL"
                return meta, None
            instructions = walmart_location_instructions(url)
            params.update({"url": WALMART_LOCATION_START_URL, "js_instructions": json.dumps(instructions)})
        try:
            _transport_log(url, "zenrows_json", 0, None, "request_started", "response", event="request")
            response = requests.get(ZENROWS_API_URL, params=params, timeout=max(self.zenrows_timeout, 180))
            response_text = response.text or ""
            meta.update({
                "status": response.status_code,
                "final_url": url,
                "elapsed_sec": round(time.time() - started, 2),
                "html_len": len(response_text),
                "blocked": is_blocked_html(response_text, response.url),
            })
            if response.status_code == 429:
                meta["retry_after"] = getattr(response, "headers", {}).get("Retry-After")
            try:
                payload = response.json()
            except Exception as exc:
                meta["error"] = f"json parse {type(exc).__name__}"
                return meta, None
            if isinstance(payload, dict):
                meta["xhr_count"] = len(payload.get("xhr") or [])
                captured_html = payload.get("html")
                if isinstance(captured_html, str) and captured_html.strip():
                    meta["blocked"] = is_blocked_html(captured_html, url)
            if set_location:
                if response.status_code != 200 or not isinstance(payload, dict):
                    meta["error"] = "location request failed"
                    return meta, None
                meta["blocked"] = is_blocked_html(payload.get("html") or "", url)
                if meta["blocked"]:
                    meta["error"] = "Walmart page blocked"
                    return meta, None
                report = payload.get("js_instructions_report") or {}
                if report.get("instructions_failed") != 0 or report.get("instructions_executed") != len(instructions):
                    meta["error"] = "location instructions incomplete"
                    return meta, None
                pickup_index = None
                shipping_index = None
                guest_error = False
                for index, request in enumerate(payload.get("xhr") or []):
                    if not isinstance(request, dict):
                        continue
                    request_url = request.get("url") or ""
                    is_pickup = "/graphql/setPickup/" in request_url
                    is_shipping = "/graphql/setFulfillmentIntent/" in request_url
                    if not is_pickup and not is_shipping:
                        continue
                    if is_pickup:
                        pickup_index = None
                        guest_error = False
                    else:
                        shipping_index = None
                    try:
                        body = json.loads(request.get("body") or "{}")
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(body, dict):
                        continue
                    if is_pickup:
                        guest_error = guest_error or any(
                            isinstance(error, dict) and 'guestAccount' in str(error.get('message') or '')
                            for error in (body.get('errors') or [])
                        )
                        pickup = body
                        for key in ("data", "fulfillmentMutations", "setPickup", "fulfillment", "pickupStore"):
                            pickup = pickup.get(key) if isinstance(pickup, dict) else None
                        if (isinstance(pickup, dict) and request.get("status_code") == 200
                                and not body.get("errors")
                                and str(pickup.get("postalCode") or "") == WALMART_ZIP
                                and str(pickup.get("storeId") or "") == WALMART_STORE):
                            pickup_index = index
                    else:
                        data = body.get("data")
                        shipping = data.get("setFulfillmentIntent") if isinstance(data, dict) else None
                        if (isinstance(shipping, dict) and request.get("status_code") == 200
                                and not body.get("errors") and not shipping.get("errors")
                                and shipping.get("status") is True
                                and shipping.get("fulfillmentOption") == "SHIPPING"):
                            shipping_index = index
                if pickup_index is None or response_zip(extract_next_data(payload.get("html") or "")) != WALMART_ZIP:
                    meta["error"] = "Walmart guest session unavailable" if guest_error else "Walmart location not confirmed"
                    return meta, None
                if shipping_index is None or shipping_index <= pickup_index:
                    meta["error"] = "Walmart shipping intent not confirmed"
                    return meta, None
                cart_unverified = False
                for request in payload.get("xhr", [])[shipping_index + 1:]:
                    if not isinstance(request, dict) or "/graphql/MergeAndGetCart/" not in (request.get("url") or ""):
                        continue
                    try:
                        body = json.loads(request.get("body") or "{}")
                    except (TypeError, ValueError):
                        body = None
                    if request.get("status_code") != 200 or not isinstance(body, dict) or body.get("errors"):
                        cart_unverified = True
                        continue
                    data = body.get("data")
                    cart_data = data.get("mergeAndGetCart") if isinstance(data, dict) else None
                    fulfillment = cart_data.get("fulfillment") if isinstance(cart_data, dict) else None
                    if not isinstance(fulfillment, dict):
                        cart_unverified = True
                        continue
                    address, store = fulfillment.get("deliveryAddress"), fulfillment.get("pickupStore")
                    values = (
                        (address.get("postalCode") if isinstance(address, dict) else None, WALMART_ZIP),
                        (store.get("storeId") if isinstance(store, dict) else None, WALMART_STORE),
                        (store.get("postalCode") if isinstance(store, dict) else None, WALMART_ZIP),
                        (fulfillment.get("intent"), "SHIPPING"),
                    )
                    if not any(value not in (None, "") for value, _ in values):
                        cart_unverified = True
                    if any(value not in (None, "") and str(value) != expected for value, expected in values):
                        meta["error"] = "Walmart cart location mismatch"
                        return meta, None
                if cart_unverified:
                    meta["error"] = "Walmart cart state unverified"
                    return meta, None
                try:
                    html_tree = lxml_html.fromstring(payload.get("html") or "")
                    if html_tree.xpath("/html/@data-walmart-search-zip") != [WALMART_ZIP]:
                        meta["error"] = "Walmart search reload location not confirmed"
                        return meta, None
                    actual_url = html_tree.xpath("/html/@data-walmart-final-url")[0]
                    actual, expected = urlparse(actual_url), urlparse(url)
                    expected_params, actual_params = parse_qs(expected.query), parse_qs(actual.query)
                    next_data = extract_next_data(payload.get("html") or "") or {}
                    query = next_data.get("query") or {}
                    expected_item = item_id_from_url(url) if expected.path.startswith('/ip/') else None
                    same_path = (item_id_from_url(actual_url) == expected_item and actual.path.startswith('/ip/')) if expected_item else actual.path.rstrip("/") == expected.path.rstrip("/")
                    if expected.path.rstrip('/') == '/search' and not _search_location_confirmed(next_data):
                        meta["error"] = "Walmart search location not confirmed"
                        return meta, None
                    if expected_item:
                        if not _detail_location_confirmed(next_data):
                            meta["error"] = "Walmart detail location not confirmed"
                            return meta, None
                        expected_params = {key: [value] for key, value in product_scope_query_params(url).items()}
                        product = get_initial_data(next_data).get("product") or {}
                        actual_item = product.get("usItemId") if isinstance(product, dict) else None
                        actual_item = actual_item or (query.get("id") if isinstance(query, dict) else None)
                        if str(actual_item or "") != expected_item:
                            raise ValueError("target item mismatch")
                    if (actual.hostname != expected.hostname or not same_path
                            or any(actual_params.get(key) != value for key, value in expected_params.items())):
                        raise ValueError("target URL mismatch")
                    expected_page = expected_params.get("page", ["1"])[0]
                    if expected_page != "1" and (not isinstance(query, dict) or str(query.get("page") or "") != expected_page):
                        raise ValueError("target page missing or mismatched")
                    if isinstance(query, dict):
                        for key in ("q", "page"):
                            if key in expected_params and key in query and str(query[key]) != expected_params[key][0]:
                                raise ValueError("target page mismatch")
                except (IndexError, TypeError, ValueError):
                    meta["error"] = "Walmart target URL not confirmed"
                    return meta, None
            return meta, payload
        except Exception as exc:
            meta.update({"elapsed_sec": round(time.time() - started, 2), "error": type(exc).__name__, "error_class": type(exc).__name__})
            return meta, None

    def fetch_with_location(self, url, wait_ms=6000):
        if not _WALMART_LOCATION_FLOW_VERIFIED:
            return {"source": "zenrows_json", "status": None, "blocked": False,
                    "error": "Walmart 11581 location flow unverified"}, None
        cls = WalmartNextDataClient
        with cls._location_lock:
            if time.monotonic() < cls._location_retry_after:
                return {"source": "zenrows_json", "status": None, "blocked": False,
                        "error": "location setup temporarily paused"}, None
        meta, payload = self.fetch_zenrows_json_response(url, wait_ms=wait_ms, set_location=True)
        with cls._location_lock:
            if time.monotonic() < cls._location_retry_after:
                pass
            elif payload is not None:
                cls._location_failures = 0
                cls._location_retry_after = 0
            else:
                cls._location_failures += 1
                if cls._location_failures >= 3:
                    cls._location_failures = 0
                    cls._location_retry_after = time.monotonic() + 600
        return meta, payload

    def fetch_similar_product_names(self, url, current_item=None, wait_ms=6000, limit=30, *, browser_blocked=False):
        attempts = []
        if self.renderer is not None and not browser_blocked:
            cached = self._rendered_pages.get(url)
            for use_cache in ([True, False] if cached else [False]):
                started = time.monotonic()
                route = "similar_cached" if use_cache else "similar_browser"
                try:
                    meta, html_text = cached if use_cache else self.renderer.fetch_html(url, wait_for_similar=True)
                except Exception as exc:
                    meta, html_text = {"source": "browser_render", "error": type(exc).__name__}, ""
                if not isinstance(meta, dict):
                    meta = {"source": "browser_render", "error": "invalid browser metadata"}
                attempts.append(meta)
                next_data = extract_next_data(html_text)
                product = get_initial_data(next_data).get("product") or {}
                if not isinstance(product, dict):
                    product = {}
                actual_item = product.get("usItemId") or item_id_from_url(product.get("canonicalUrl"))
                names = None
                if (meta.get("content_valid") and not meta.get("blocked") and current_item
                        and str(actual_item or "") == str(current_item)):
                    self._rendered_pages[url] = (meta, html_text)
                    names = (parse_similar_product_names_from_html(html_text, limit=limit)
                             or parse_similar_product_names(next_data, current_item=current_item, limit=limit))
                if names:
                    meta["similar_count"] = names.count(" ||| ") + 1
                    if not self._verified_render_location(meta):
                        meta["location_verified"] = False
                        print("[LOCATION WARNING] Walmart similar products: browser ZIP 11581 not verified")
                    _transport_log(url, route, time.monotonic() - started, meta.get("status"),
                                   "ok", "none", success=True)
                    return {"names": names, "source": "browser_render", "meta": meta, "attempts": attempts}
                _transport_log(url, route, time.monotonic() - started, meta.get("status"),
                               "blocked" if meta.get("blocked") else "no_valid_similar_products",
                               "similar_browser" if use_cache else "zenrows_json")
        if browser_blocked:
            _transport_log(url, "similar_browser", 0, None, "prior_explicit_block", "zenrows_json", event="skip")
        started = time.monotonic()
        try:
            meta, payload = self.fetch_zenrows_json_response(url, wait_ms=wait_ms)
        except Exception as exc:
            meta, payload = {"source": "zenrows_json", "error": type(exc).__name__}, None
        attempts.append(meta)
        names = None
        if meta.get("status") == 200 and not meta.get("blocked"):
            names = parse_similar_product_names_from_json_response(
                payload, current_item=current_item, limit=limit,
            )
        if names:
            meta["similar_count"] = names.count(" ||| ") + 1
        else:
            meta["similar_count"] = 0
        _transport_log(url, "zenrows_json", time.monotonic() - started, meta.get("status"),
                       "ok" if names else "blocked" if meta.get("blocked") else
                       "request_error" if meta.get("error") else "no_valid_similar_products",
                       "none", success=bool(names), error_class=meta.get("error_class"))
        return {"names": names, "source": meta.get("source"), "meta": meta, "attempts": attempts}

    @staticmethod
    def _verified_render_location(meta):
        return (isinstance(meta, dict) and meta.get("location_verified") is True
                and meta.get("location_zip") == WALMART_ZIP)

    @staticmethod
    def _usable_detail_or_review(url, next_data):
        if not isinstance(next_data, dict):
            return False
        path = urlparse(url).path
        if path.startswith("/ip/"):
            product = get_initial_data(next_data).get("product")
            if not isinstance(product, dict):
                return False
            item = product.get("usItemId") or product.get("id") or item_id_from_url(product.get("canonicalUrl"))
            try:
                price = _price_string(product.get("priceInfo") or {})
            except (AttributeError, TypeError, ValueError):
                price = None
            has_price = bool(price and re.search(r"\$\s*\d[\d,]*(?:\.\d{1,2})?", price))
            name = product.get("name")
            has_name = isinstance(name, str) and bool(name.strip())
            if item and has_name and not has_price:
                print(f"[DETAIL WARNING] item={item}: current price missing or invalid")
            return bool(item and (has_name or has_price))
        if path.startswith("/reviews/"):
            expected_page = parse_qs(urlparse(url).query).get("page", ["1"])[0]
            actual_page = (next_data.get("query") or {}).get("page") or "1"
            return (review_response_scope_error(next_data, item_id_from_url(url), url) is None
                    and str(actual_page) == str(expected_page)
                    and _review_page_node(next_data) is not None)
        return True

    @staticmethod
    def _invalid_response_reason(url, data):
        path = urlparse(url).path
        item = item_id_from_url(url)
        if path.startswith("/reviews/"):
            if review_response_scope_error(data, item, url):
                return "review_scope_mismatch"
            expected = parse_qs(urlparse(url).query).get("page", ["1"])[0]
            actual = (data.get("query") or {}).get("page") or "1"
            if str(actual) != str(expected):
                return "review_page_mismatch"
        elif path.startswith("/ip/"):
            product = get_initial_data(data).get("product")
            if isinstance(product, dict):
                actual = product.get("usItemId") or item_id_from_url(product.get("canonicalUrl"))
                if item and actual and str(actual) != item:
                    return "product_id_mismatch"
        return "response_incomplete_or_mismatched"

    def _fetch_next_data_with_render(
        self, url, direct_retries, use_zenrows, js_render_fallback, accept_response,
        accept_direct_review,
    ):
        attempts = []
        routes = []
        is_review = urlparse(url).path.startswith("/reviews/")
        trial_direct = is_review and not self.direct_enabled and accept_direct_review is not None
        gate = getattr(self.renderer, "review_direct_gate", None) if trial_direct else None
        if not isinstance(gate, ReviewDirectGate):
            gate = None
        if self.direct_enabled:
            routes.append(("direct", lambda: self.fetch_direct_html(url, retries=direct_retries)))
        elif trial_direct:
            routes.append(("direct", lambda: self.fetch_direct_html(url, retries=0, timeout=5)))
        routes.append(("browser_render", lambda: self.renderer.fetch_html(url)))
        if use_zenrows:
            routes.append(("zenrows_static", lambda: self.fetch_zenrows_html(url, js_render=False)))
            if js_render_fallback:
                routes.append(("zenrows_js", lambda: self.fetch_zenrows_html(url, js_render=True)))
        for index, (source, fetch) in enumerate(routes):
            started = time.monotonic()
            next_route = routes[index + 1][0] if index + 1 < len(routes) else "none"
            review_gate = gate if source == "direct" else None
            ticket = review_gate.start() if review_gate is not None else None
            if review_gate is not None and ticket is None:
                _transport_log(url, source, 0, None, "review_direct_paused", next_route, event="skip")
                continue
            try:
                meta, html_text = fetch()
                meta = dict(meta) if isinstance(meta, dict) else {"error": "invalid response metadata"}
            except Exception as exc:
                meta, html_text = {"error": type(exc).__name__, "error_class": type(exc).__name__}, ""
            meta.setdefault("source", source)
            attempts.append(meta)
            next_data = extract_next_data(html_text)
            usable = meta.get("content_valid") if source == "browser_render" else meta.get("status") == 200
            if not usable or meta.get("blocked") or not next_data:
                if ticket is not None:
                    review_gate.finish(ticket, item_id_from_url(url), meta, accepted=False)
                reason = ("blocked" if meta.get("blocked") else
                          meta.get("error") or ("http_status" if not usable else "next_data_missing"))
                # Metadata can originate from a provider; never log arbitrary text.
                if reason not in {"blocked", "http_status", "next_data_missing", "challenge timeout", "page readiness timeout"}:
                    reason = "timeout" if "timeout" in str(reason).lower() else "request_error"
                _transport_log(url, source, time.monotonic() - started, meta.get("status"), reason.replace(" ", "_"), next_route,
                               error_class=meta.get("error_class"))
                continue
            incomplete_direct = False
            try:
                valid = (self._usable_detail_or_review(url, next_data)
                         and (accept_response is None or accept_response(next_data)))
                if valid and trial_direct and source == "direct":
                    incomplete_direct = not accept_direct_review(next_data)
                    valid = not incomplete_direct
            except (AttributeError, KeyError, TypeError, ValueError):
                valid = False
            if ticket is not None:
                review_gate.finish(ticket, item_id_from_url(url), meta, accepted=valid)
            if not valid:
                meta["error"] = ("direct review page incomplete or repeated" if incomplete_direct
                                 else "detail or review response incomplete or mismatched")
                reason = ("review_page_incomplete_or_repeated" if incomplete_direct
                          else self._invalid_response_reason(url, next_data))
                _transport_log(url, source, time.monotonic() - started, meta.get("status"),
                               reason, next_route)
                continue
            if source == "browser_render":
                meta.setdefault("location_zip", None)
                if not self._verified_render_location(meta):
                    meta["location_verified"] = False
                self._rendered_pages[url] = (meta, html_text)
            if source != "browser_render":
                meta["location_zip"] = response_zip(next_data)
                meta["location_verified"] = _response_location_confirmed(url, next_data)
            record_location = getattr(self.renderer, "record_location", None)
            summarized = record_location is not None and record_location(meta, source) is True
            if not summarized and (not is_review or (source == "browser_render" and not meta["location_verified"])):
                label = "LOCATION" if meta["location_verified"] else "LOCATION WARNING"
                print(f"[{label}] Walmart {urlparse(url).path}: source={source}, "
                      f"expected ZIP {WALMART_ZIP}, observed {meta['location_zip'] or 'unknown'}, "
                      f"verified={meta['location_verified']}")
            _transport_log(url, source, time.monotonic() - started, meta.get("status"), "ok", "none", success=True)
            return {"next_data": next_data, "html": html_text, "source": source,
                    "meta": meta, "attempts": attempts}
        return {"next_data": None, "html": "", "source": None, "meta": None, "attempts": attempts}

    def fetch_next_data(
        self,
        url,
        direct_retries=1,
        use_zenrows=True,
        js_render_fallback=True,
        accept_response=None,
        *,
        accept_direct_review=None,
    ):
        if self.renderer is not None:
            return self._fetch_next_data_with_render(
                url, direct_retries, use_zenrows, js_render_fallback, accept_response,
                accept_direct_review,
            )
        attempts = []
        needs_location = not urlparse(url).path.startswith("/reviews/")
        disabled_note = "; automatic 11581 setup disabled (flow unverified)" if not _WALMART_LOCATION_FLOW_VERIFIED else ""
        fallback = None
        fallback_elapsed = 0
        if self.direct_enabled:
            route_started = time.monotonic()
            meta, html_text = self.fetch_direct_html(url, retries=direct_retries)
            if meta:
                attempts.append(meta)
            next_data = extract_next_data(html_text)
            try:
                valid = self._usable_detail_or_review(url, next_data) and (accept_response is None or accept_response(next_data))
            except (AttributeError, TypeError, ValueError):
                valid = False
            if next_data and meta and not valid:
                meta["error"] = self._invalid_response_reason(url, next_data)
                next_data = None
            route_ok = bool(next_data and meta and meta.get("status") == 200 and not meta.get("blocked"))
            if not route_ok:
                reason = ("blocked" if meta and meta.get("blocked") else
                          meta["error"] if meta and meta.get("error") in {
                                  "response_incomplete_or_mismatched", "product_id_mismatch", "review_scope_mismatch", "review_page_mismatch",
                              } else
                          "request_error" if meta and meta.get("error") else
                          "http_status" if not meta or meta.get("status") != 200 else "next_data_missing")
                _transport_log(url, "direct", time.monotonic() - route_started, meta.get("status") if meta else None,
                               reason, "zenrows_static" if use_zenrows else "none",
                               error_class=meta.get("error_class") if meta else None)
            if route_ok:
                candidate = {"next_data": next_data, "html": html_text, "source": meta.get("source"), "meta": meta, "attempts": attempts}
                if not needs_location or _response_location_confirmed(url, next_data):
                    if needs_location:
                        meta["location_zip"] = WALMART_ZIP
                        meta["location_verified"] = True
                        print(f"[LOCATION] Walmart {urlparse(url).path}: ZIP {WALMART_ZIP} confirmed via {meta.get('source')}{disabled_note}")
                    _transport_log(url, "direct", time.monotonic() - route_started, meta.get("status"), "ok", "none", success=True)
                    return candidate
                fallback = candidate
                fallback_elapsed = time.monotonic() - route_started
        if use_zenrows and (fallback is None or _WALMART_LOCATION_FLOW_VERIFIED):
            for js_render in ([False, True] if js_render_fallback else [False]):
                route_started = time.monotonic()
                meta, html_text = self.fetch_zenrows_html(url, js_render=js_render)
                attempts.append(meta)
                next_data = extract_next_data(html_text)
                try:
                    valid = self._usable_detail_or_review(url, next_data) and (accept_response is None or accept_response(next_data))
                except (AttributeError, TypeError, ValueError):
                    valid = False
                if next_data and not valid:
                    meta["error"] = self._invalid_response_reason(url, next_data)
                    next_data = None
                route = "zenrows_js" if js_render else "zenrows_static"
                route_ok = bool(next_data and meta.get("status") == 200 and not meta.get("blocked"))
                if not route_ok:
                    reason = ("blocked" if meta.get("blocked") else
                              meta["error"] if meta.get("error") in {
                                  "response_incomplete_or_mismatched", "product_id_mismatch", "review_scope_mismatch", "review_page_mismatch",
                              } else
                              "request_error" if meta.get("error") else
                              "http_status" if meta.get("status") != 200 else "next_data_missing")
                    _transport_log(url, route, time.monotonic() - route_started, meta.get("status"), reason,
                                   "zenrows_js" if not js_render and js_render_fallback else ("location_fallback" if fallback else "none"),
                                   error_class=meta.get("error_class"))
                if route_ok:
                    candidate = {"next_data": next_data, "html": html_text, "source": meta.get("source"), "meta": meta, "attempts": attempts}
                    if not needs_location or _response_location_confirmed(url, next_data):
                        if needs_location:
                            meta["location_zip"] = WALMART_ZIP
                            meta["location_verified"] = True
                            print(f"[LOCATION] Walmart {urlparse(url).path}: ZIP {WALMART_ZIP} confirmed via {meta.get('source')}{disabled_note}")
                        _transport_log(url, route, time.monotonic() - route_started, meta.get("status"), "ok", "none", success=True)
                        return candidate
                    if fallback is None:
                        fallback = candidate
                        fallback_elapsed = time.monotonic() - route_started
                    if not _WALMART_LOCATION_FLOW_VERIFIED:
                        break
        if fallback:
            actual_zip = response_zip(fallback["next_data"]) or "unknown"
            fallback["meta"]["location_zip"] = actual_zip
            fallback["meta"]["location_verified"] = False
            reason = next((attempt.get("error") for attempt in reversed(attempts)
                           if attempt.get("source") == "zenrows_js" and attempt.get("error")), None)
            if not reason:
                reason = ('shipping or store context unverified' if urlparse(url).path.startswith('/ip/')
                          else 'page location context unverified') if actual_zip == WALMART_ZIP else 'location mismatch'
            print(f"[LOCATION WARNING] Walmart {urlparse(url).path}: expected ZIP {WALMART_ZIP}, observed {actual_zip}; using {fallback['source']}; reason={reason}{disabled_note}")
            _transport_log(url, fallback["source"], fallback_elapsed, fallback["meta"].get("status"), "location_unverified", "none", success=True, event="selection")
            return fallback
        if needs_location:
            reason = next((attempt.get("error") for attempt in reversed(attempts)
                           if attempt.get("source") == "zenrows_js" and attempt.get("error")), None)
            print(f"[LOCATION WARNING] Walmart {urlparse(url).path}: ZIP {WALMART_ZIP} not confirmed; no usable response; reason={reason or 'no valid response'}{disabled_note}")
        return {"next_data": None, "html": "", "source": None, "meta": None, "attempts": attempts}


def _walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _content_values(node):
    values = []
    if isinstance(node, dict):
        for key in ("text", "value", "contDesc"):
            text = collapse_ws(node.get(key))
            if text:
                values.append(text)
        for child in node.values():
            values.extend(_content_values(child))
    elif isinstance(node, list):
        for child in node:
            values.extend(_content_values(child))
    return values


def _unique_texts(values):
    seen = set()
    result = []
    for value in values:
        text = collapse_ws(value)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _badge_texts(item):
    return _unique_texts(_content_values({"badge": item.get("badge"), "badges": item.get("badges")}))


def _find_text_containing(texts, *needles):
    for text in texts:
        lower = text.lower()
        if all(needle.lower() in lower for needle in needles):
            return text
    return None


AVAILABILITY_BADGE_SPECS = {
    "pick_up_availability": {
        "mem_id": "L1051",
        "labels": ("Free pickup as soon as", "Pickup as soon as", "Free pickup"),
    },
    "fastest_delivery": {
        "mem_id": "L1053",
        "labels": ("Free shipping, arrives", "Shipping, arrives", "Free shipping"),
    },
    "delivery_availability": {
        "mem_id": "L1052",
        "labels": ("Delivery as soon as",),
    },
}

AVAILABILITY_PHRASE_FIELDS = {
    "free pickup": "pick_up_availability",
    "free shipping": "fastest_delivery",
    "delivery": "delivery_availability",
}


def _availability_field(field_or_phrase):
    key = collapse_ws(field_or_phrase)
    if not key:
        return None
    if key in AVAILABILITY_BADGE_SPECS:
        return key
    return AVAILABILITY_PHRASE_FIELDS.get(key.lower())


def _availability_value_from_text(value, field_name):
    field_name = _availability_field(field_name)
    spec = AVAILABILITY_BADGE_SPECS.get(field_name)
    text = collapse_ws(value)
    if not spec or not text:
        return None

    for label in spec["labels"]:
        match = re.fullmatch(
            rf"{re.escape(label)}(?:\s+|,\s*)(.+)",
            text,
            re.I,
        )
        if match:
            return normalize_availability_value(match.group(1), field_name)
    return None


def normalize_availability_value(value, field_name):
    """Keep only a field's value, never a fulfillment label or another field."""
    field_name = _availability_field(field_name)
    if field_name not in AVAILABILITY_BADGE_SPECS:
        return None

    text = collapse_ws(value)
    if not text:
        return None

    inline_value = _availability_value_from_text(text, field_name)
    if inline_value:
        return inline_value

    lower = text.lower().strip(" ,.-")
    all_labels = {
        label.lower()
        for spec in AVAILABILITY_BADGE_SPECS.values()
        for label in spec["labels"]
    }
    invalid_values = all_labels | {
        "arrives",
        "as soon as",
        "at a",
        "delivery",
        "nearby store",
        "pickup at a",
    }
    if (
        lower in invalid_values
        or lower.startswith("pickup at a")
        or lower.startswith("as soon as")
        or lower.startswith("arrives")
    ):
        return None
    if any(label in lower for label in all_labels):
        return None
    return text


def _delivery_value_from_text(value, phrase):
    return _availability_value_from_text(value, phrase)


def _availability_member_values(member):
    values = []
    for content in member.get("content") or []:
        if not isinstance(content, dict):
            continue
        value = collapse_ws(content.get("value") or content.get("text"))
        if value:
            values.append(value)
    return values


def _value_from_availability_member(member, field_name):
    spec = AVAILABILITY_BADGE_SPECS[field_name]
    values = _availability_member_values(member)
    for index, value in enumerate(values):
        if not any(label.lower() in value.lower() for label in spec["labels"]):
            continue
        inline_value = _availability_value_from_text(value, field_name)
        if inline_value:
            return inline_value
        if index + 1 < len(values):
            return normalize_availability_value(values[index + 1], field_name)
        return None
    return None


def _find_following_badge_value(item, phrase):
    field_name = _availability_field(phrase)
    spec = AVAILABILITY_BADGE_SPECS.get(field_name)
    if not spec:
        return None

    groups = (((item.get("badges") or {}).get("groupsV2")) or [])
    members = [
        member
        for group in groups
        if isinstance(group, dict)
        for member in (group.get("members") or [])
        if isinstance(member, dict)
    ]

    # Verified Walmart fulfillment members: pickup=L1051,
    # delivery=L1052, shipping=L1053.
    for member in members:
        if str(member.get("memId") or "") == spec["mem_id"]:
            return _value_from_availability_member(member, field_name)

    # Fallback stays inside one member carrying this field's own label.
    for member in members:
        values = _availability_member_values(member)
        if any(
            label.lower() in value.lower()
            for value in values
            for label in spec["labels"]
        ):
            return _value_from_availability_member(member, field_name)
    return None


def _included_service_offer_count(item):
    for module in item.get("addOnServices") or []:
        if not isinstance(module, dict):
            continue
        if module.get("serviceType") != "SERVICES":
            continue
        group_count = 0
        for group in module.get("groups") or []:
            if not isinstance(group, dict) or group.get("groupType") != "INCLUDED_SERVICES":
                continue
            services = group.get("services") or []
            if any(isinstance(service, dict) and service.get("offerId") for service in services):
                group_count += 1
        if group_count <= 0:
            continue

        service_title = collapse_ws(module.get("serviceTitle")) or ""
        declared_match = re.search(
            r"(?<!\d)(\d{1,2})\s+free\s+offers?\b",
            service_title,
            re.I,
        )
        if declared_match:
            declared_count = normalize_int(declared_match.group(1))
            if declared_count != group_count:
                continue
        return str(group_count)
    return None


def _extract_offer_count(item):
    if not isinstance(item, dict):
        return None

    included_service_count = _included_service_offer_count(item)
    if included_service_count:
        return included_service_count

    for text in _badge_texts(item):
        match = re.search(r"(\d+)\s+free\s+offers?", text, re.I)
        if match:
            return normalize_count_text(match.group(1))
    return None


def _offer_count_from_text(value):
    text = " ".join(str(value or "").split())
    if not text:
        return None
    match = re.search(r"(?<!\d)(\d{1,2})\s+free\s+offers?(?:\b|,)", text, re.I)
    if not match:
        return None
    count = normalize_int(match.group(1))
    if count is None or count <= 0 or count > 99:
        return None
    return str(count)


def _is_buy_box_offer_context(node):
    current = node
    for _ in range(8):
        if current is None:
            break
        tag = str(getattr(current, "tag", "") or "").lower()
        if tag in {"script", "style", "noscript"}:
            return False
        attr_text = " ".join(
            str(current.get(name) or "")
            for name in ("id", "class", "data-testid", "aria-label")
        ).lower()
        if "buy-box-inner-container" in attr_text or "buy box" in attr_text or "buybox" in attr_text:
            return True
        current = current.getparent()
    return False


def parse_offer_count_from_html(html_text):
    if not html_text:
        return None
    try:
        tree = lxml_html.fromstring(html_text)
    except Exception:
        return None
    for text_node in tree.xpath(
        "//text()[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'free offers')]"
    ):
        parent = text_node.getparent()
        if parent is None or not _is_buy_box_offer_context(parent):
            continue
        count = _offer_count_from_text(text_node)
        if count:
            return count
    return None


def _extract_available_quantity(item):
    text = _find_text_containing(_badge_texts(item), "only", "left")
    return normalize_count_text(text)


def _extract_inventory_status(item):
    return _find_text_containing(_badge_texts(item), "low stock")


def _extract_sku_status(item):
    parts = []
    if item.get("isSponsoredFlag"):
        parts.append("Sponsored")
    for text in _badge_texts(item):
        if text.lower() == "rollback":
            parts.append("Rollback")
    return ", ".join(_unique_texts(parts)) if parts else None


def _listing_object_item_id(item):
    if not isinstance(item, dict):
        return None
    for key in ("usItemId", "itemId", "id"):
        value = item.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text.isdigit():
            return text
    return None


def _is_listing_product(item):
    if not isinstance(item, dict):
        return False
    url = item.get("canonicalUrl") or item.get("productPageUrl")
    url_item = item_id_from_url(url or "")
    object_item = _listing_object_item_id(item)
    if object_item and url_item and object_item != url_item:
        return False
    return bool(item.get("name") and url_item)


def _canonical_listing_card_url(card):
    candidates = []
    for href in card.xpath(".//a[@href]/@href"):
        absolute_url = absolute_walmart_url(href)
        if not absolute_url:
            continue
        parsed = urlparse(absolute_url)
        if "/sp/track" in parsed.path:
            redirect_url = (parse_qs(parsed.query).get("rd") or [None])[0]
            canonical_url = absolute_walmart_url(redirect_url)
            is_tracking = True
        else:
            canonical_url = absolute_url
            is_tracking = False
        if item_id_from_url(canonical_url):
            candidates.append((is_tracking, canonical_url))
    if not candidates:
        return None
    candidates.sort(key=lambda row: row[0])
    return candidates[0][1]


def parse_listing_card_element(card):
    product_url = _canonical_listing_card_url(card)
    title_nodes = card.xpath(".//h3[@data-automation-id='product-title']")
    retailer_sku_name = collapse_ws(title_nodes[0].text_content()) if title_nodes else None
    offer = None
    for text_node in card.xpath(
        ".//text()[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'free offer')]"
    ):
        parent = text_node.getparent()
        if parent is None or str(parent.tag).lower() in {"script", "style", "noscript"}:
            continue
        offer = _offer_count_from_text(text_node)
        if offer:
            break
    badge_texts = _unique_texts(
        collapse_ws(node.text_content())
        for node in card.xpath(
            ".//span[@data-testid='badgeTagComponent'] | .//div[contains(@class, 'ff-text-wrapper')]"
        )
    )

    def delivery_value(field_name):
        spec = AVAILABILITY_BADGE_SPECS[field_name]
        for label in spec["labels"]:
            text_nodes = card.xpath(
                ".//text()[contains("
                "translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
                f"'{label.lower()}')]"
            )
            for text_node in text_nodes:
                current = text_node.getparent()
                for _ in range(3):
                    if current is None:
                        break
                    container_text = collapse_ws(
                        " ".join(current.xpath(".//text()"))
                    )
                    lower = (container_text or "").lower()
                    present_fields = {
                        candidate_field
                        for candidate_field, candidate_spec in AVAILABILITY_BADGE_SPECS.items()
                        if any(
                            candidate_label.lower() in lower
                            for candidate_label in candidate_spec["labels"]
                        )
                    }
                    if present_fields == {field_name}:
                        parsed = normalize_availability_value(
                            container_text,
                            field_name,
                        )
                        if parsed:
                            return parsed
                    current = current.getparent()
        return None

    final_sku_price = None
    original_sku_price = None
    for price_node in card.xpath(".//*[@data-automation-id='product-price']"):
        price_text = collapse_ws(price_node.text_content())
        current_match = re.search(
            r"current price\s+(?:Now\s+)?(\$\s*[\d,]+(?:\.\d{1,2})?)",
            price_text or "",
            re.I,
        )
        was_match = re.search(
            r"\bWas\s+(\$\s*[\d,]+(?:\.\d{1,2})?)",
            price_text or "",
            re.I,
        )
        if current_match:
            final_sku_price = format_money(current_match.group(1))
        if was_match:
            original_sku_price = format_money(was_match.group(1))
        if final_sku_price:
            break

    sku_status_parts = []
    if card.xpath(".//*[normalize-space(.)='Sponsored']"):
        sku_status_parts.append("Sponsored")
    if card.xpath(".//*[normalize-space(.)='Rollback']"):
        sku_status_parts.append("Rollback")

    available_match = None
    for text in badge_texts:
        available_match = re.search(r"\bonly\s+([\d,]+)\s+left\b", text, re.I)
        if available_match:
            break
    available_quantity = normalize_count_text(available_match.group(1)) if available_match else None
    inventory_status = next(
        (text for text in badge_texts if text.lower() == "low stock"),
        None,
    )
    return {
        "retailer_sku_name": retailer_sku_name,
        "offer": offer,
        "final_sku_price": final_sku_price,
        "original_sku_price": original_sku_price,
        "pick_up_availability": delivery_value("pick_up_availability"),
        "fastest_delivery": delivery_value("fastest_delivery"),
        "delivery_availability": delivery_value("delivery_availability"),
        "sku_status": ", ".join(_unique_texts(sku_status_parts)) if sku_status_parts else None,
        "available_quantity_for_purchase": available_quantity,
        "inventory_status": inventory_status,
        "product_url": product_url,
    }


def _listing_items_from_next_data(next_data):
    """Return products only from Walmart's primary search-results stack."""
    initial_data = get_initial_data(next_data)
    stacks = (initial_data.get("searchResult") or {}).get("itemStacks") or []
    for stack in stacks:
        if not isinstance(stack, dict):
            continue
        title = collapse_ws(stack.get("title")) or ""
        if not title.lower().startswith("results for "):
            continue
        items = stack.get("items")
        if not isinstance(items, list):
            return []
        return [item for item in items if _is_listing_product(item)]
    return []


def listing_page_matches(next_data, page_number, final_url=None):
    query = (next_data or {}).get('query') or {}
    if not isinstance(query, dict):
        return False
    url_page = parse_qs(urlparse(final_url or '').query).get('page', [None])[0]
    return all(page is None or str(page) == str(page_number)
               for page in (query.get('page'), url_page))


def has_listing_products(next_data, page_number, final_url=None):
    return listing_page_matches(next_data, page_number, final_url) and bool(_listing_items_from_next_data(next_data))


def parse_listing_products(next_data, *, account_name, page_type, page_number, calendar_week, batch_id):
    products = []
    for item in _listing_items_from_next_data(next_data):
        product_url = absolute_walmart_url(item.get("canonicalUrl") or item.get("productPageUrl"))
        final_sku_price, original_sku_price = _listing_price_values(
            item.get("priceInfo")
        )
        products.append({
            "account_name": account_name,
            "page_type": page_type,
            "retailer_sku_name": collapse_ws(item.get("name")),
            "offer": _extract_offer_count(item),
            "final_sku_price": final_sku_price,
            "original_sku_price": original_sku_price,
            "pick_up_availability": _find_following_badge_value(item, "Free pickup"),
            "fastest_delivery": _find_following_badge_value(item, "Free shipping"),
            "delivery_availability": _find_following_badge_value(item, "Delivery"),
            "sku_status": _extract_sku_status(item),
            "available_quantity_for_purchase": _extract_available_quantity(item),
            "inventory_status": _extract_inventory_status(item),
            "main_rank": 0,
            "bsr_rank": 0,
            "page_number": page_number,
            "product_url": product_url,
            "calendar_week": calendar_week,
            "crawl_datetime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "batch_id": batch_id,
        })
    return products


def _price_string(price_info):
    if not isinstance(price_info, dict):
        return None
    for key in ("currentPrice", "price", "itemPrice"):
        value = price_info.get(key)
        if isinstance(value, dict):
            for nested_key in ("priceString", "priceDisplay", "linePrice", "linePriceDisplay", "price"):
                formatted = format_money(value.get(nested_key))
                if formatted:
                    return formatted
        else:
            formatted = format_money(value)
            if formatted:
                return formatted
    for key in ("linePrice", "linePriceDisplay"):
        formatted = format_money(price_info.get(key))
        if formatted:
            return formatted
    additional_fees = price_info.get("additionalFees")
    estimated_total = additional_fees.get("estimatedTotalPrice") if isinstance(additional_fees, dict) else None
    if isinstance(estimated_total, dict):
        for nested_key in ("priceString", "price"):
            formatted = format_money(estimated_total.get(nested_key))
            if formatted:
                return formatted
    return None


def _was_price_string(price_info):
    if not isinstance(price_info, dict):
        return None
    for key in ("wasPrice", "comparisonPrice"):
        value = price_info.get(key)
        if isinstance(value, dict):
            for nested_key in ("priceString", "priceDisplay", "linePrice", "linePriceDisplay", "price"):
                formatted = format_money(value.get(nested_key))
                if formatted:
                    return formatted
        else:
            formatted = format_money(value)
            if formatted:
                return formatted
    return None


def _listing_price_values(price_info):
    if not isinstance(price_info, dict):
        return None, None

    final_sku_price = None
    for key in ("linePrice", "linePriceDisplay"):
        final_sku_price = format_money(price_info.get(key))
        if final_sku_price:
            break
    if not final_sku_price:
        final_sku_price = _price_string(price_info)
    return final_sku_price, _was_price_string(price_info)


def _dollar_amount_string(value):
    text = collapse_ws(value)
    if text:
        match = re.search(r"\$\s*[\d,]+(?:\.\d{1,2})?", text)
        if match:
            return match.group(0).replace("$ ", "$")

    formatted = format_money(value)
    if formatted and formatted.startswith("$"):
        return formatted
    return None


def _savings_string(price_info):
    if not isinstance(price_info, dict):
        return None
    for key in ("savingsAmount", "savings", "savingsAmt"):
        value = price_info.get(key)
        if isinstance(value, dict):
            for nested_key in ("priceString", "priceDisplay", "linePrice", "linePriceDisplay", "price"):
                formatted = _dollar_amount_string(value.get(nested_key))
                if formatted and formatted not in ("$0.00", "$0"):
                    return formatted
        else:
            formatted = _dollar_amount_string(value)
            if formatted and formatted not in ("$0.00", "$0"):
                return formatted
    return None


def _detail_prices(price_info, html_text):
    current = _price_string(price_info)
    original = _was_price_string(price_info)
    savings = _savings_string(price_info)
    result = (current, original, savings)
    if (not current or not html_text or (original and savings) or "hero-price" not in html_text
            or ("strike-through-price" not in html_text and "dollar-saving" not in html_text)):
        return result
    try:
        tree = lxml_html.fromstring(html_text)
    except (ValueError, lxml_html.etree.ParserError):
        return result
    # Use the selected offer's price section, excluding sticky clones and option/recommendation cards.
    sections = tree.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' buy-box-column ')]"
        "//*[@data-seo-id='hero-price']/ancestor::section[1]"
    )
    if len(sections) != 1:
        return result

    def amount(xpath):
        nodes = sections[0].xpath(xpath)
        if len(nodes) == 1:
            amounts = re.findall(r"\$\s*\d[\d,]*(?:\.\d{1,2})?", nodes[0].text_content())
            if len(amounts) == 1:
                return amounts[0].replace(" ", "")
        return None

    def dollars(value):
        if value and re.fullmatch(r"\$\d[\d,]*(?:\.\d{1,2})?", value):
            return Decimal(value[1:].replace(",", ""))
        return None

    shown_price = dollars(amount(".//*[@data-seo-id='hero-price']"))
    if shown_price is None or shown_price != dollars(current):
        return result
    shown_original = amount(".//*[@data-seo-id='strike-through-price']")
    shown_savings = amount(".//*[@data-testid='dollar-saving']")
    if ((original and shown_original and dollars(original) != dollars(shown_original))
            or (savings and shown_savings and dollars(savings) != dollars(shown_savings))):
        return result
    was, saved = dollars(original or shown_original), dollars(savings or shown_savings)
    if ((was is not None and was <= shown_price) or (saved is not None and saved <= 0)
            or (was is not None and saved is not None and was - shown_price != saved)):
        return result
    return current, original or shown_original, savings or shown_savings


def _review_entries(reviews_node, limit):
    rows = []
    if not isinstance(reviews_node, dict):
        return rows
    for review in reviews_node.get("customerReviews") or []:
        if not isinstance(review, dict):
            continue
        text = collapse_ws(review.get("reviewText") or review.get("text") or review.get("reviewBody"))
        if text:
            review_id = review.get("reviewId") or review.get("id")
            rows.append((("id", str(review_id)) if review_id else ("text", text), text))
        if len(rows) >= limit:
            break
    return rows


def _review_texts_from_reviews_node(reviews_node, limit=10):
    return [text for _, text in _review_entries(reviews_node, limit)]

def find_reviews_node(value):
    found = None
    for node in _walk(value):
        reviews = node.get("customerReviews") if isinstance(node, dict) else None
        if isinstance(reviews, list):
            if found is not None and node != found:
                return None
            found = node
    return found


def _review_page_node(next_data):
    reviews = get_initial_data(next_data).get("reviews")
    if isinstance(reviews, dict) and isinstance(reviews.get("customerReviews"), list):
        return reviews
    return find_reviews_node(next_data)


def parse_review_page(next_data, limit=10, *, include_keys=False):
    reviews_node = _review_page_node(next_data)
    if not reviews_node:
        return {
            "reviews": [],
            "total_review_count": None,
            "star_rating": None,
            "count_of_star_ratings": None,
        }
    entries = _review_entries(reviews_node, limit)
    parsed = {
        "reviews": [text for _, text in entries],
        "total_review_count": parse_text_review_count(reviews_node),
        "star_rating": format_star_rating(
            reviews_node.get("roundedAverageOverallRating")
            or reviews_node.get("averageOverallRating")
        ),
        "count_of_star_ratings": parse_star_rating_count(reviews_node),
    }
    if include_keys:
        parsed["review_keys"] = [key for key, _ in entries]
    return parsed


def review_page_summary(parsed):
    """Return the endpoint's own summary only when its counts and rating agree."""
    reviews = normalize_int(parsed.get("total_review_count"))
    ratings = normalize_int(parsed.get("count_of_star_ratings"))
    stars = parsed.get("star_rating")
    if reviews is None or reviews < 0 or (ratings is not None and ratings < reviews):
        return None
    if stars == "No ratings yet" and (ratings or reviews):
        return None
    if stars and stars != "No ratings yet" and (not re.fullmatch(r"[0-5](?:\.\d+)?", stars) or float(stars) > 5):
        return None
    if ratings == 0:
        if stars not in (None, "No ratings yet", "0.0"):
            return None
        stars = "No ratings yet"
    return {"count_of_reviews": parsed["total_review_count"], "star_rating": stars,
            "count_of_star_ratings": parsed.get("count_of_star_ratings")}


def format_reviews(review_texts, limit=20):
    rows = []
    for text in review_texts:
        cleaned = collapse_ws(text)
        if not cleaned:
            continue
        rows.append(cleaned)
        if len(rows) >= limit:
            break
    if not rows:
        return None
    return " ||| ".join(f"review{index} - {text}" for index, text in enumerate(rows, 1))


SKU_POPULARITY_BADGE_VALUES = {
    "overall pick",
    "best seller",
    "clearance",
    "reduced price",
    "flash deal",
    "sale",
    "popular pick",
}


def parse_text_review_count(*nodes):
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for key in (
            "reviewsWithTextCount",
            "reviewWithTextCount",
            "textReviewCount",
            "customerReviewCount",
        ):
            value = format_count_text(node.get(key))
            if value is not None:
                return value
    return None


def parse_star_rating_count(*nodes):
    rating_keys = (
        "totalReviewCount",
        "ratingCount",
        "ratingsCount",
        "totalRatings",
    )
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for key in rating_keys:
            value = format_count_text(node.get(key))
            if value is not None:
                return value
    return None


def parse_sku_popularity(product):
    values = []
    for text in _badge_texts(product):
        lower = text.lower()
        if any(token in lower for token in ("cart", "bought", "purchased", "pickup", "delivery", "shipping", "left")):
            continue
        if lower == "price when purchased online":
            continue
        if lower in SKU_POPULARITY_BADGE_VALUES:
            values.append(text)
    values = _unique_texts(values)
    return ", ".join(values) if values else None


def parse_social_counts(product):
    texts = _badge_texts(product)
    added_to_carts = None
    purchased_yesterday = None
    for text in texts:
        lower = text.lower()
        if "cart" in lower and added_to_carts is None:
            added_to_carts = normalize_count_text(text)
        if ("bought" in lower or "purchased" in lower) and purchased_yesterday is None:
            purchased_yesterday = normalize_count_text(text)
    return {
        "number_of_ppl_added_to_carts": added_to_carts,
        "number_of_ppl_purchased_yesterday": purchased_yesterday,
        "sku_popularity": parse_sku_popularity(product),
    }


def parse_discount_type(product, price_info=None):
    price_info = price_info if isinstance(price_info, dict) else product.get("priceInfo") or {}
    for text in _content_values(price_info):
        if collapse_ws(text) == "Price when purchased online":
            return "Price when purchased online"
    try:
        if "Price when purchased online" in json.dumps(price_info, ensure_ascii=False):
            return "Price when purchased online"
    except TypeError:
        pass
    return None


def parse_discount_type_from_html(html_text):
    if not html_text:
        return None
    try:
        tree = lxml_html.fromstring(html_text)
    except Exception:
        return None
    values = tree.xpath(
        "//div[@data-testid='ip-legal-policy-component' "
        "and not(ancestor::div[contains(@class, 'sticky-buy-box-column')])]//span/text()"
    )
    for value in values:
        if collapse_ws(value) == "Price when purchased online":
            return "Price when purchased online"
    return None


SIMILAR_HTML_XPATHS = (
    "//*[@id='ip-carousel-Similar items you might like']//h3[@data-automation-id='product-title']/text()",
    "//*[@id='ip-carousel-Similar items you might like']//span[@data-automation-id='product-title']/text()",
    "//div[starts-with(@id, 'ip-carousel-') and contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'similar items')]//h3[@data-automation-id='product-title']/text()",
    "//div[starts-with(@id, 'ip-carousel-') and contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'similar items')]//span[@data-automation-id='product-title']/text()",
)
SIMILAR_MODULE_TITLES = {
    "see similar items",
    "similar items you might like",
    "compare with similar items",
}
SIMILAR_IMAGE_NAME_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)(?:$|\?)", re.I)
SIMILAR_UUID_IMAGE_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"(?:\.[0-9a-f]+)?\.(?:jpe?g|png|webp|gif|avif)$",
    re.I,
)
SIMILAR_MOJIBAKE_REPLACEMENTS = (
    ("\u00e2\u20ac\u009d", "\u201d"),
)


def repair_similar_text_encoding(value):
    if value is None:
        return None
    text = str(value)
    for polluted, repaired in SIMILAR_MOJIBAKE_REPLACEMENTS:
        text = text.replace(polluted, repaired)
    return text


def _similar_product_item_id(node):
    url = node.get("canonicalUrl") or node.get("productPageUrl") or node.get("productUrl") or ""
    item = node.get("usItemId") or node.get("itemId") or item_id_from_url(url)
    node_id = node.get("id")
    if not item and str(node_id or "").isdigit():
        item = node_id
    item = str(item).strip() if item is not None else None
    return item if item and item.isdigit() else None


def _similar_product_name(node):
    name = collapse_ws(repair_similar_text_encoding(
        node.get("name") or node.get("title") or node.get("productName")
    ))
    if not name:
        return None
    lower = name.lower()
    if len(name) < 8:
        return None
    if SIMILAR_IMAGE_NAME_RE.search(lower) or SIMILAR_UUID_IMAGE_RE.match(lower):
        return None
    return name


def _iter_similar_module_products(module):
    configs = module.get("configs") if isinstance(module, dict) else None
    if not isinstance(configs, dict):
        return
    for key in ("products", "items"):
        value = configs.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, dict):
                if isinstance(item.get("product"), dict):
                    yield item["product"]
                else:
                    yield item


def _similar_data_root(payload):
    data = get_initial_data(payload)
    if not isinstance(data, dict) or not (data.get("contentLayout") or {}).get("modules"):
        data = ((payload or {}).get("data") or {}) if isinstance(payload, dict) else {}
    return data if isinstance(data, dict) else {}


def _iter_similar_next_data_modules(next_data):
    data = _similar_data_root(next_data)
    modules = ((data.get("contentLayout") or {}).get("modules") or [])
    for module in modules:
        if not isinstance(module, dict):
            continue
        if module.get("type") != "ItemCarousel":
            continue
        configs = module.get("configs") if isinstance(module.get("configs"), dict) else {}
        title = collapse_ws(configs.get("title") or module.get("name")) or ""
        title_key = title.lower()
        if title_key in SIMILAR_MODULE_TITLES:
            yield module


def _join_unique_similar_names(pairs, current_item=None, limit=30):
    names = []
    seen = set()
    current_item = str(current_item) if current_item else None
    for item, name in pairs:
        item = str(item).strip() if item is not None else None
        name = collapse_ws(repair_similar_text_encoding(name))
        if not name or not item or (current_item and item == current_item):
            continue
        key = (item, name.lower())
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
        if len(names) >= limit:
            break
    return " ||| ".join(names) if names else None


def parse_similar_product_names_from_html(html_text, limit=30):
    if not html_text:
        return None
    try:
        tree = lxml_html.fromstring(html_text)
    except Exception:
        return None
    for xpath in SIMILAR_HTML_XPATHS:
        pairs = []
        for index, value in enumerate(tree.xpath(xpath), 1):
            name = collapse_ws(value)
            if name:
                pairs.append((str(index), name))
        result = _join_unique_similar_names(pairs, limit=limit)
        if result:
            return result
    return None


def parse_similar_product_names(next_data, current_item=None, limit=30):
    pairs = []
    for module in _iter_similar_next_data_modules(next_data):
        for node in _iter_similar_module_products(module) or []:
            item = _similar_product_item_id(node)
            name = _similar_product_name(node)
            if item and name:
                pairs.append((item, name))
    return _join_unique_similar_names(pairs, current_item=current_item, limit=limit)


def parse_similar_product_names_from_json_response(response_json, current_item=None, limit=30):
    if not isinstance(response_json, dict):
        return None

    for request in response_json.get("xhr") or []:
        if not isinstance(request, dict):
            continue
        request_url = request.get("url") or ""
        body = request.get("body") or ""
        if (
            "ItemByIdBtf" not in request_url
            and "orchestra/pdp/graphql" not in request_url
            and "Similar items" not in body
        ):
            continue
        try:
            payload = json.loads(body)
        except Exception:
            continue
        result = parse_similar_product_names(
            payload,
            current_item=current_item,
            limit=limit,
        )
        if result:
            return result

    return parse_similar_product_names_from_html(response_json.get("html") or "", limit=limit)


# Below-the-fold item-page API. The page loads it after hydration; the detail HTML carries its inputs.
# The persisted-query hash is resolved by btf_hash.resolve (env, cache, JS-chunk discovery, last-resort value).
BTF_SIMILAR_TITLE = "similar items you might like"
_SELLER_ID_RE = re.compile(r"[0-9A-F]{32}")


def build_btf_request(item, next_data, page_url, query_hash):
    """Build the ItemByIdBtf POST from an already fetched detail response, or return (None, reason)."""
    import uuid
    data = get_initial_data(next_data) if next_data else {}
    layout = (data.get("contentLayout") or {}) if isinstance(data, dict) else {}
    meta = layout.get("pageMetadata") or {}
    if not item or not meta.get("p13nMetadata") or not meta.get("lazyModules"):
        return None, "p13n_inputs_missing"
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    seller = product.get("sellerId")
    if not (isinstance(seller, str) and _SELLER_ID_RE.fullmatch(seller)):
        return None, "seller_missing"
    availability = product.get("availabilityStatus")
    availability = availability if isinstance(availability, str) and availability else "IN_STOCK"
    variables = {
        "bbe": True, "channel": "WWW", "eCc": True, "eSb": True, "enableClickTrackingURL": False,
        "enableDetailedBeacon": False, "enableExploreStylesModule": False, "enableFaqV2": False,
        "enableItemInsights": False, "enableMultiSave": False, "enableOptimisticWeightUpdate": False,
        "enablePromotionMessages": False, "enableRxDrugScheduleModal": False, "enableSignInToSeePrice": False,
        "enableVariantMigration": False, "epsv": True, "fIdml": False, "fIdmlOrMrkDscrp": True,
        "fMrkDscrp": True, "fRev": False, "fSId": True, "fetchP13N": True, "iId": str(item),
        "isMobile": False, "layout": ["itemPageTwoGridDesktop"],
        "p13nCls": {
            "availabilityStatus": availability, "lazyModules": meta["lazyModules"], "p13NCallType": "BTF",
            "p13nMetadata": meta["p13nMetadata"], "pageId": str(item), "skipPtcFetch": True,
            "userClientInfo": {"callType": "CLIENT", "isZipLocated": True},
            "userReqInfo": {"enableSlaBadgeV2": True, "isMoreOptionsTileEnabled": True,
                            "refererContext": {"itemSwitchContext": {"refererItem": None, "sizeReferer": None,
                                                                     "sizeReferers": None},
                                               "source": "itempage", "sourceId": None,
                                               "variantSwitch": False, "wmlspartner": None}},
            "winnerDetails": {"fulfillmentOptions": ["SHIPPING"], "sellerId": seller, "storeId": ""},
        },
        "pageType": "ItemPageGlobalDesktop", "postProcessingVersion": 2, "tenant": "WM_GLASS", "version": "v2",
    }
    platform_version = (next_data.get("runtimeConfig") or {}).get("appVersion") if isinstance(next_data, dict) else None
    if not (isinstance(platform_version, str) and platform_version.startswith("usweb-")):
        return None, "platform_version_missing"
    trace = uuid.uuid4().hex
    headers = {"x-o-platform-version": platform_version,
        "accept": "application/json", "content-type": "application/json", "accept-language": "en-US",
        "x-o-bu": "WALMART-US", "x-o-mart": "B2C", "x-o-platform": "rweb", "tenant-id": "elh9ie",
        "x-o-segment": "oaoh", "x-o-ccm": "server", "x-o-gql-query": "query ItemByIdBtf",
        "x-apollo-operation-name": "ItemByIdBtf", "wm_mp": "true", "x-latency-trace": "1",
        "x-enable-server-timing": "1", "callType": "CLIENT", "x-o-item-id": str(item), "WM_PAGE_URL": page_url,
        "x-o-correlation-id": uuid.uuid4().hex[:36], "wm_qos.correlation_id": uuid.uuid4().hex[:36],
        "traceparent": f"00-{trace}-{uuid.uuid4().hex[:16]}-00", "wm-client-traceid": trace,
        "baggage": ("trafficType=customer,deviceType=desktop,renderScope=CSR,webRequestSource=Browser,"
                    f"pageName=itemPage,isomorphicSessionId={uuid.uuid4().hex[:21]},"
                    f"renderViewId={uuid.uuid4()},requestTs={int(time.time() * 1000)}"),
    }
    api = f"https://www.walmart.com/orchestra/pdp/graphql/ItemByIdBtf/{query_hash}/ip/{item}"
    return (api, headers, {"variables": variables}), None


def parse_btf_similar(payload, current_item, limit=30):
    """Return (names, status). status: ok | not_provided (other carousels present) | invalid."""
    if not isinstance(payload, dict) or payload.get("errors"):
        return None, "invalid"
    modules = (((payload.get("data") or {}).get("contentLayout") or {}).get("modules") or [])
    if not modules:
        return None, "invalid"
    pairs, other_carousel = [], False
    for module in modules:
        if not isinstance(module, dict) or module.get("type") != "ItemCarousel":
            continue
        configs = module.get("configs") if isinstance(module.get("configs"), dict) else {}
        products = list(_iter_similar_module_products(module))
        if collapse_ws(configs.get("title")).lower() == BTF_SIMILAR_TITLE:
            for node in products:
                item, name = _similar_product_item_id(node), _similar_product_name(node)
                if item and name:
                    pairs.append((item, name))
        elif products:
            other_carousel = True
    names = _join_unique_similar_names(pairs, current_item=current_item, limit=limit)
    if names:
        return names, "ok"
    return None, ("not_provided" if other_carousel else "invalid")


def _idml_spec_value(initial_data, display_name):
    idml = initial_data.get("idml") if isinstance(initial_data, dict) else None
    if not isinstance(idml, dict):
        return None
    target = str(display_name or "").strip().lower()
    for row in idml.get("specifications") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("name") or "").strip().lower() == target:
            value = collapse_ws(row.get("value"))
            if value:
                return value
    for group in idml.get("specificationsV2") or []:
        if not isinstance(group, dict):
            continue
        for row in group.get("specificationGroup") or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("displayName") or "").strip().lower() != target:
                continue
            values = row.get("attributeValue") or []
            if isinstance(values, list) and values:
                return collapse_ws(values[0])
    return None


def parse_detail_product(next_data, html_text=None):
    initial_data = get_initial_data(next_data)
    product = initial_data.get("product") or {}
    reviews_node = initial_data.get("reviews")
    if not isinstance(reviews_node, dict) or not reviews_node:
        reviews_node = find_reviews_node(initial_data) or {}
    price_info = product.get("priceInfo") or {}
    final_price, original_price, savings = _detail_prices(price_info, html_text)
    social = parse_social_counts(product)
    item = product.get("usItemId") or product.get("id") or item_id_from_url(product.get("canonicalUrl") or "")
    retailer_sku_name_similar = (
        parse_similar_product_names_from_html(html_text)
        or parse_similar_product_names(next_data, current_item=item)
    )
    visible_star_rating, visible_rating_count = parse_visible_rating_summary_from_html(html_text)
    product_ratings = format_count_text(product.get("numberOfReviews"))
    node_ratings = parse_star_rating_count(reviews_node)
    product_stars = format_star_rating(product.get("averageRating"))
    node_stars = format_star_rating(reviews_node.get("roundedAverageOverallRating") or reviews_node.get("averageOverallRating"))
    different_lookup = (product.get("id") and reviews_node.get("lookupId")
                        and str(product["id"]) != str(reviews_node["lookupId"]))
    if different_lookup and ((product_ratings and node_ratings and product_ratings != node_ratings)
                             or (product_stars and node_stars and product_stars != node_stars)):
        reviews_node = {}
        node_ratings = node_stars = None
    count_of_reviews = parse_text_review_count(reviews_node, product)
    count_of_star_ratings = visible_rating_count or product_ratings or node_ratings
    star_rating = visible_star_rating or product_stars or node_stars
    if count_of_star_ratings == "0" and count_of_reviews in (None, "0"):
        count_of_reviews, star_rating = "0", "No ratings yet"
    return {
        "item": str(item) if item else None,
        "retailer_sku_name": collapse_ws(product.get("name")),
        "offer": parse_offer_count_from_html(html_text),
        "count_of_reviews": count_of_reviews,
        "star_rating": star_rating,
        "count_of_star_ratings": count_of_star_ratings,
        "final_sku_price": final_price,
        "original_sku_price": original_price,
        "savings": savings,
        "discount_type": parse_discount_type(product, price_info),
        "sku_popularity": social["sku_popularity"],
        "number_of_ppl_purchased_yesterday": social["number_of_ppl_purchased_yesterday"],
        "number_of_ppl_added_to_carts": social["number_of_ppl_added_to_carts"],
        "inline_reviews": _review_texts_from_reviews_node(reviews_node, limit=10),
        "sku": _idml_spec_value(initial_data, "Model"),
        "screen_size": _idml_spec_value(initial_data, "Screen size"),
        "retailer_sku_name_similar": retailer_sku_name_similar,
    }
