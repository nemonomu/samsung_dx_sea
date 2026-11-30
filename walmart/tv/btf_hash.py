"""Find the persisted-query hash of Walmart's ItemByIdBtf call instead of hard-coding it.

The hash lives in one of the item page's static JS chunks as ``name:"ItemByIdBtf",hash:"<64 hex>"``.
Resolution order: env override -> disk cache for the same site build -> scan the chunks the detail
HTML references (the chunk that held it last time first) -> built-in last-resort value.
Static chunks come from Walmart's asset CDN, not from the www.walmart.com request clock.
"""
import json
import os
import re
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OPERATION = 'ItemByIdBtf'
FALLBACK_HASH = '063142fa7dabcaa23bfaaf09fe4fb7651e60942a6d09cd6334b70e0b85f40a9e'  # observed 2026-11-30
_HASH_RE = re.compile(r'name\s*:\s*"ItemByIdBtf"\s*,\s*hash\s*:\s*"([0-9a-f]{64})"')
_CHUNK_RE = re.compile(r'(?:src|href)="([^"]*?/_next/static/chunks/[^"]+?\.js)"')
_CHUNK_ID_RE = re.compile(r'/chunks/(\d+)[-.]')
SCAN_WORKERS = 6  # static CDN chunks only; the www.walmart.com clock is not involved
_lock = threading.Lock()
_memory = {}          # build_id -> hash found during this run
_failed_builds = set()  # builds where discovery already failed this run (do not rescan every item)


def cache_path():
    return Path(tempfile.gettempdir()) / 'walmart_us_btf_hash.json'


def chunk_urls(html, asset_prefix=''):
    urls, seen = [], set()
    for raw in _CHUNK_RE.findall(html or ''):
        url = raw if raw.startswith('http') else (asset_prefix or '') + raw
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def find_in_text(text):
    match = _HASH_RE.search(text or '')
    return match.group(1) if match else None


def _read_cache(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _write_cache(path, value):
    try:
        Path(path).write_text(json.dumps(value), encoding='utf-8')
    except OSError:
        pass  # a missing cache only costs one rescan


def default_fetch_text(url):
    from curl_cffi import requests as curl_requests
    response = curl_requests.get(url, timeout=30, impersonate='chrome')
    if response.status_code != 200:
        raise RuntimeError(f'chunk http {response.status_code}')
    return response.text


def resolve(next_data, html, *, fetch_text=default_fetch_text, path=None, max_chunks=400, refresh=False):
    """Return (hash, source). source: env | cache | discovered | fallback."""
    forced = os.getenv('WALMART_TV_BTF_HASH')
    if forced:
        return forced, 'env'
    data = next_data if isinstance(next_data, dict) else {}
    build_id = str(data.get('buildId') or '')
    path = path or cache_path()
    with _lock:
        if not refresh:
            if build_id in _memory:
                return _memory[build_id], 'cache'
            cached = _read_cache(path)
            if build_id and cached.get('buildId') == build_id and cached.get('hash'):
                _memory[build_id] = cached['hash']
                return cached['hash'], 'cache'
        elif build_id:
            _memory.pop(build_id, None)
            _failed_builds.discard(build_id)
        if build_id in _failed_builds:
            return FALLBACK_HASH, 'fallback'
        urls = chunk_urls(html, data.get('assetPrefix') or '')
        previous = _read_cache(path).get('chunk')
        urls = urls[:max_chunks]
        name = lambda url: url.rsplit('/', 1)[-1]
        first = [url for url in urls if previous and (name(url).startswith(f'{previous}-')
                                                       or name(url).startswith(f'{previous}.'))]
        rest = [url for url in urls if url not in first]

        def probe(url):
            try:
                return url, find_in_text(fetch_text(url))
            except Exception:
                return url, None

        def hit(url, found):
            chunk = _CHUNK_ID_RE.search(url)
            _memory[build_id] = found
            _write_cache(path, {'buildId': build_id, 'hash': found, 'chunk': chunk.group(1) if chunk else None})
            return found, 'discovered'

        for url in first:  # the chunk that held it last time, one request
            url, found = probe(url)
            if found:
                return hit(url, found)
        with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
            for start in range(0, len(rest), SCAN_WORKERS * 2):
                for url, found in pool.map(probe, rest[start:start + SCAN_WORKERS * 2]):
                    if found:
                        return hit(url, found)
        _failed_builds.add(build_id)
        return FALLBACK_HASH, 'fallback'
