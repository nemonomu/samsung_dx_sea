"""Recover failed optional fields without replacing confirmed primary values."""
import re
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from walmart.tv.lab_next_data import WalmartLabClient
from walmart.tv.wmart_tv_next_data import (
    build_review_url, item_id_from_url, normalize_int, parse_review_page,
    product_scope_query_params, review_page_summary,
)
from walmart.tv.wmart_tv_save_recovery import atomic_json, json_value


REVIEW_FIELDS = ('count_of_reviews', 'count_of_star_ratings', 'star_rating', 'detailed_review_content')


def _needs_first_page(row, page_one):
    pending = row.get('_lab_failed_urls') or []
    return page_one in pending or (not pending and bool(row.get('_review_mismatch')))


class PartialQueue:
    """Persist primary values before deferred recovery, without replacing an older snapshot."""
    def __init__(self, directory, batch_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', str(batch_id or '')):
            raise ValueError('invalid batch ID')
        self.directory = Path(directory) / str(batch_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.batch_id = str(batch_id)

    def _path(self, product):
        url = product.get('product_url') or ''
        if not url or not item_id_from_url(url):
            raise ValueError('missing product identity')
        return self.directory / (hashlib.sha256(url.encode('utf-8')).hexdigest() + '.pending.json')

    def add(self, product, row):
        path = self._path(product)
        payload = json.loads(json.dumps({'version': 1, 'batch_id': self.batch_id,
                                         'product': product, 'row': row}, default=json_value))
        if path.exists():
            existing = json.loads(path.read_text(encoding='utf-8'))
            if existing != payload:
                raise ValueError('existing primary snapshot differs')
            return path
        try:
            atomic_json(path, payload)
        except FileExistsError:
            existing = json.loads(path.read_text(encoding='utf-8'))
            if existing != payload:
                raise ValueError('existing primary snapshot differs')
        return path

    def read(self, product):
        path = self._path(product)
        if not path.exists():
            return None
        return self.versions(product)[-1]

    def versions(self, product):
        path = self._path(product)
        candidates = [path] + sorted(candidate for candidate in self.directory.glob(
            path.name.replace('.pending.json', '.progress.*.json')) if not candidate.name.endswith('.saved.json'))
        rows = []
        for candidate in candidates:
            data = json.loads(candidate.read_text(encoding='utf-8'))
            if (data.get('version') != 1 or data.get('batch_id') != self.batch_id
                    or data.get('product', {}).get('product_url') != product.get('product_url')
                    or not isinstance(data.get('row'), dict)):
                raise ValueError('partial snapshot scope mismatch')
            rows.append(data['row'])
        return rows

    def entries(self):
        for path in sorted(self.directory.glob('*.pending.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                product = data.get('product')
                if not isinstance(product, dict) or self._path(product) != path:
                    raise ValueError('partial snapshot identity mismatch')
                yield product, self.versions(product)
            except Exception as exc:
                yield None, {'file': path.name, 'error': type(exc).__name__}

    def progress(self, product, row, events):
        previous = self.read(product)
        if previous is None:
            raise ValueError('missing primary snapshot')
        page_one = build_review_url(previous.get('item'), 1, product.get('product_url'))
        replaced_group = _needs_first_page(previous, page_one) and any(
            event.get('stage') == 'review' and event.get('status') == 'group_recovered'
            and event.get('url') == page_one for event in events)
        for key, value in previous.items():
            if replaced_group and key in REVIEW_FIELDS:
                continue
            if key.startswith('_') or value in (None, ''):
                continue
            current = row.get(key)
            if key == 'detailed_review_content':
                if current != value and not str(current or '').startswith(str(value) + ' ||| '):
                    raise ValueError('confirmed reviews changed')
            elif current != value:
                raise ValueError(f'confirmed field changed: {key}')
        path = self._path(product)
        name = path.name.replace('.pending.json', f'.progress.{time.time_ns():020d}.{uuid.uuid4().hex}.json')
        payload = {'version': 1, 'batch_id': self.batch_id, 'product': product, 'row': row, 'events': events}
        atomic_json(self.directory / name, payload)

    def complete(self, product):
        path = self._path(product)
        if path.exists():
            destination = path.with_name(path.name.replace('.pending.json', f'.{uuid.uuid4().hex}.saved.json'))
            os.replace(path, destination)
            for progress in self.directory.glob(path.name.replace('.pending.json', '.progress.*.json')):
                if not progress.name.endswith('.saved.json'):
                    os.replace(progress, progress.with_name(progress.name.replace('.json', '.saved.json')))


def _rating(value):
    match = re.search(r'\d+(?:\.\d+)?', str(value or ''))
    return float(match.group()) if match else None


def _summary_matches(row, parsed):
    for field in ('count_of_reviews', 'count_of_star_ratings'):
        left, right = normalize_int(row.get(field)), normalize_int(parsed.get('total_review_count' if field == 'count_of_reviews' else field))
        if left is not None and right is not None and left != right:
            return False
    left, right = _rating(row.get('star_rating')), _rating(parsed.get('star_rating'))
    return not (left is not None and right is not None and left != right)


def recover_partial(crawler, product, initial, transport, *, client=None):
    """Return a new row and events; the original row remains unchanged."""
    row = dict(initial)
    client = client or WalmartLabClient(transport, 'backup')
    item = str(initial.get('item') or '')
    pending = list(initial.get('_lab_failed_urls') or [])
    remaining = []
    events = []
    recovered_pages = set()
    product_url = product.get('product_url')
    page_one = build_review_url(item, 1, product_url)
    if _needs_first_page(initial, page_one):
        # A failed first page leaves the source of the whole group unverified. Rebuild
        # from the same scoped first page before replacing any previously saved values.
        notes = []
        content, summary, complete = crawler.collect_reviews_next_data(
            item, None, [], product, next_data_client=client, record_errors=False,
            note_collector=notes, log=False)
        verified = any(note.get('stage') == 'review_page1_verified' for note in notes)
        lost_summary = any(initial.get(field) not in (None, '') and summary.get(field) in (None, '')
                           for field in ('count_of_reviews', 'star_rating', 'count_of_star_ratings'))
        if verified and complete and not lost_summary:
            row.update(summary)
            row['detailed_review_content'] = content
            row.pop('_review_mismatch', None)
            row['_fast_errors'] = [error for error in row.get('_fast_errors') or []
                                   if not str(error.get('stage', '')).startswith('review_')]
            events.append({'stage': 'review', 'status': 'group_recovered', 'url': page_one})
        else:
            remaining.extend(pending or [page_one])
            events.append({'stage': 'review', 'status': 'unresolved', 'url': page_one})
        pending = []
    for url in pending:
        if not urlparse(url).path.startswith('/reviews/'):
            continue
        if (str(item_id_from_url(url)) != item
                or product_scope_query_params(url) != product_scope_query_params(product_url)):
            remaining.append(url)
            events.append({'stage': 'review', 'status': 'identity_mismatch'})
            continue
        result = client.fetch_next_data(url)
        data = result.get('next_data')
        if not data:
            remaining.append(url)
            events.append({'stage': 'review', 'status': 'failed', 'attempts': result.get('attempts') or []})
            continue
        parsed = parse_review_page(data, limit=10)
        if review_page_summary(parsed) is None or not _summary_matches(row, parsed):
            remaining.append(url)
            events.append({'stage': 'review', 'status': 'summary_mismatch'})
            continue
        existing = str(row.get('detailed_review_content') or '')
        parts = existing.split(' ||| ') if existing else []
        known = {re.sub(r'^review\d+\s*-\s*', '', part, flags=re.I).strip() for part in parts}
        original_count = len(parts)
        for text in parsed.get('reviews') or []:
            text = ' '.join(str(text).split())
            if text and text not in known and len(parts) < 20:
                parts.append(f'review{len(parts) + 1} - {text}')
                known.add(text)
        if len(parts) == original_count:
            remaining.append(url)
            events.append({'stage': 'review', 'status': 'unverified', 'reason': 'no_new_review_bodies'})
            continue
        row['detailed_review_content'] = ' ||| '.join(parts) if parts else None
        recovered_pages.add(parse_qs(urlparse(url).query).get('page', ['1'])[0])
        events.append({'stage': 'review', 'status': 'recovered',
                       'page': parse_qs(urlparse(url).query).get('page', ['1'])[0],
                       'attempts': result.get('attempts') or []})

    if initial.get('_lab_similar_deferred') and not initial.get('retailer_sku_name_similar'):
        result = client.fetch_similar_product_names(product.get('product_url'), current_item=item)
        location = (result.get('meta') or {}).get('location_zip')
        original_location = initial.get('_detail_location_zip')
        names = crawler._normalize_similar_value(result.get('names'))
        if names and location and original_location and location == original_location:
            row['retailer_sku_name_similar'] = names
            row['_lab_similar_deferred'] = False
            events.append({'stage': 'similar', 'status': 'recovered'})
        else:
            events.append({'stage': 'similar', 'status': 'unresolved',
                           'reason': 'missing_data_or_location_unverified'})

    row['_lab_failed_urls'] = remaining
    if row.get('_fast_errors'):
        row['_fast_errors'] = [error for error in row['_fast_errors']
                               if not any(error.get('stage') == f'review_page{page}_next_data'
                                          for page in recovered_pages)]
    mismatch = row.get('_review_mismatch')
    if mismatch:
        mismatch = dict(mismatch)
        mismatch['collected_review_bodies'] = crawler._formatted_review_count(row.get('detailed_review_content'))
        if mismatch['collected_review_bodies'] >= mismatch.get('expected_review_bodies', 0):
            row.pop('_review_mismatch', None)
        else:
            row['_review_mismatch'] = mismatch
            # The recovered content remains incomplete; keep attempted pages pending.
            row['_lab_failed_urls'] = list(dict.fromkeys(remaining + [url for url in pending
                                        if urlparse(url).path.startswith('/reviews/')]))
    return row, events
