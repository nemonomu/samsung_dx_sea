"""Stage original Walmart listing rows and recover failed pages after the primary pass."""
import json
import os
import tempfile
from pathlib import Path

from walmart.tv.wmart_tv_next_data import get_initial_data, item_id_from_url


class ListingPass:
    def __init__(self, crawler, state_path):
        self.crawler = crawler
        self.state_path = Path(state_path)
        self.pages = {}
        self.applied = set()
        self.saved_total = 0
        self.events = []
        self.confirmed_end = None
        if self.state_path.exists():
            self.restore()

    def restore(self):
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        if (state.get('batch_id') != self.crawler.batch_id
                or state.get('page_type') != self.crawler.page_type
                or not isinstance(state.get('pages'), dict)):
            raise ValueError('listing checkpoint scope mismatch')
        self.pages = {int(page): result for page, result in state['pages'].items()}
        self.events = state.get('events') or []
        self.confirmed_end = state.get('confirmed_end')
        rank = 'main_rank' if self.crawler.page_type == 'main' else 'bsr_rank'
        page_field = 'main_page_number' if self.crawler.page_type == 'main' else 'bsr_page_number'
        cursor = self.crawler.db_conn.cursor()
        try:
            cursor.execute(f'''SELECT product_url, {rank}, {page_field} FROM wmart_tv_product_list
                               WHERE account_name = %s AND batch_id = %s AND {rank} IS NOT NULL''',
                           (self.crawler.account_name, self.crawler.batch_id))
            rows = [row for row in cursor.fetchall() if row[1] not in (None, '', 0, '0')]
        finally:
            cursor.close()
        self.crawler.saved_items = {str(item_id_from_url(row[0])) for row in rows if item_id_from_url(row[0] or '')}
        self.crawler.current_rank = max((int(row[1]) for row in rows if row[1] is not None), default=0)
        self.saved_total = len(rows)
        db_pages = {int(row[2]) for row in rows if row[2] is not None}
        empty_pages = {int(event['page']) for event in self.events
                       if event.get('stage') == 'save' and event.get('status') == 'saved'
                       and event.get('rows') == 0}
        self.applied = {page for page in db_pages | empty_pages
                        if page in self.pages and self.pages[page].get('status') == 'ok'}

    def persist(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        state = {'batch_id': self.crawler.batch_id, 'page_type': self.crawler.page_type,
                 'pages': self.pages, 'applied': sorted(self.applied),
                 'saved_total': self.saved_total, 'events': self.events,
                 'confirmed_end': self.confirmed_end}
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.state_path.parent,
                                         delete=False, suffix='.tmp') as output:
            name = output.name
            json.dump(state, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.replace(name, self.state_path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def fetch(self, page, phase):
        client = self.crawler.next_data_client
        client.phase = phase
        try:
            rows = self.crawler.crawl_page_direct(page, use_zenrows=False)
            result = client.last_result or {}
            if not rows:
                return {'status': 'failed', 'records': [], 'attempts': result.get('attempts') or []}
            metadata = result.get('meta') or {}
            data = get_initial_data(result.get('next_data') or {})
            search = data.get('searchResult') or (data.get('data') or {}).get('searchResult') or {}
            pagination = search.get('paginationV2') or {}
            max_page = pagination.get('maxPage') if isinstance(pagination, dict) else None
            return {'status': 'ok', 'records': rows, 'source': result.get('source'),
                    'zip': metadata.get('location_zip'), 'max_page': max_page,
                    'attempts': result.get('attempts') or []}
        except Exception as exc:
            return {'status': 'failed', 'records': [], 'error': type(exc).__name__, 'attempts': []}

    def eligible_count(self):
        seen = set()
        count = 0
        for page in sorted(self.pages):
            for row in self.pages[page].get('records') or []:
                url = row.get('product_url')
                if not url:
                    continue
                item = self.crawler.extract_item(url)
                key = str(item) if item else url
                if key in seen:
                    continue
                if self.crawler.find_excluded_keyword(row.get('retailer_sku_name') or '',
                                                       self.crawler.preowned_keywords):
                    continue
                seen.add(key)
                if self.crawler.is_product_excluded(item):
                    continue
                count += 1
        return count

    @staticmethod
    def keys(page):
        return [str(item_id_from_url(row.get('product_url') or '') or '')
                for row in page.get('records') or []]

    def collect_primary(self):
        target = self.crawler.test_count if self.crawler.test_mode else self.crawler.max_products
        for page in range(1, self.crawler.max_pages + 1):
            result = self.pages.get(page)
            if result is None:
                result = self.fetch(page, 'primary')
                previous = self.pages.get(page - 1)
                if (result['status'] == 'ok' and previous and previous['status'] == 'ok'
                        and self.keys(result) == self.keys(previous)):
                    result['status'] = 'failed'
                    result['reason'] = 'repeated_page_unverified'
                self.pages[page] = result
                self.events.append({'stage': 'primary', 'page': page, 'status': result['status']})
            max_page = result.get('max_page')
            if result['status'] == 'ok' and isinstance(max_page, int) and max_page < page:
                result['status'] = 'failed'
                result['reason'] = 'pagination_end_conflict'
                self.events.append({'stage': 'primary_validation', 'page': page,
                                    'status': 'failed', 'reason': 'pagination_end_conflict'})
                if self.confirmed_end == page:
                    self.confirmed_end = None
            if result['status'] == 'ok' and isinstance(max_page, int) and page == max_page:
                self.confirmed_end = page
            self.persist()
            if self.eligible_count() >= target or self.confirmed_end is not None:
                break

    def recover_missing(self):
        for page in sorted(self.pages):
            if isinstance(self.confirmed_end, int) and page > self.confirmed_end:
                continue
            original = self.pages[page]
            if original['status'] == 'ok':
                continue
            candidate = self.fetch(page, 'backup')
            if candidate['status'] == 'ok':
                keys = self.keys(candidate)
                old_keys = [key for key in self.keys(original) if key]
                old_set = set(old_keys)
                neighbors = [(number, self.pages[number]) for number in (page - 1, page + 1)
                             if number in self.pages and self.pages[number].get('status') == 'ok']
                later = [number for number, result in self.pages.items()
                         if number > page and result.get('status') == 'ok']
                limit = candidate.get('max_page')
                reason = None
                if candidate.get('source') not in ('zenrows_static', 'zenrows_js'):
                    reason = 'backup_source_unverified'
                elif not keys or not all(keys):
                    reason = 'product_identity_unverified'
                elif old_keys != [key for key in keys if key in old_set]:
                    reason = 'confirmed_items_changed'
                elif isinstance(limit, int) and (limit < page or any(number > limit for number in later)):
                    reason = 'pagination_end_conflict'
                elif page > 1 and not neighbors:
                    reason = 'boundary_unavailable'
                checks = []
                locations = [candidate.get('zip')]
                for number, neighbor in neighbors if not reason else []:
                    neighbor_keys = self.keys(neighbor)
                    if not neighbor_keys or set(keys) == set(neighbor_keys):
                        reason = 'repeated_or_invalid_neighbor'
                        break
                    probe = self.fetch(number, 'backup')
                    checks.append({'page': number, 'status': probe.get('status'),
                                   'source': probe.get('source'), 'zip': probe.get('zip'),
                                   'attempts': probe.get('attempts') or []})
                    if (probe.get('status') != 'ok' or self.keys(probe) != neighbor_keys
                            or probe.get('source') != candidate.get('source')):
                        reason = 'boundary_order_or_route_mismatch'
                        break
                    locations.extend((neighbor.get('zip'), probe.get('zip')))
                known_locations = {value for value in locations if value}
                if not reason and len(known_locations) > 1:
                    reason = 'location_mismatch'
                candidate['boundary_checks'] = checks
                candidate['location_verified'] = bool(locations and all(locations) and len(known_locations) == 1)
                candidate['boundary_note'] = ('adjacent_page_order_compared' if checks else
                                              'first_page_no_neighbor_comparison')
                if reason:
                    candidate['status'] = 'unverified'
                    candidate['reason'] = reason
            if candidate['status'] == 'ok':
                candidate['previous_failure'] = original
                self.pages[page] = candidate
                limit = candidate.get('max_page')
                if isinstance(limit, int) and page >= limit:
                    self.confirmed_end = page
            else:
                original.setdefault('recovery_failures', []).append(candidate)
            self.events.append({'stage': 'backup', 'page': page, 'status': candidate['status'],
                                'reason': candidate.get('reason')})
            self.persist()

    def apply_contiguous(self):
        """Use the original writer in source order; never assign ranks after an unresolved gap."""
        target = self.crawler.test_count if self.crawler.test_mode else self.crawler.max_products
        for page in sorted(self.pages):
            if page > 1 and page - 1 not in self.applied:
                self.events.append({'stage': 'save', 'page': page, 'status': 'rank_gap_unresolved'})
                self.persist()
                break
            if (self.saved_total >= target or
                    (isinstance(self.confirmed_end, int) and page > self.confirmed_end)):
                break
            result = self.pages[page]
            if result['status'] != 'ok':
                self.events.append({'stage': 'save', 'page': page, 'status': 'rank_gap_unresolved'})
                self.persist()
                break
            if page in self.applied:
                continue
            previous_rank = self.crawler.current_rank
            previous_items = set(self.crawler.saved_items)
            previous_stats = dict(self.crawler.stats)
            try:
                saved = self.crawler.save_products(result['records'])
            except Exception:
                self.crawler.current_rank = previous_rank
                self.crawler.saved_items = previous_items
                self.crawler.stats.clear()
                self.crawler.stats.update(previous_stats)
                self.events.append({'stage': 'save', 'page': page, 'status': 'failed'})
                self.persist()
                raise
            amount = saved if isinstance(saved, int) else saved['insert'] + saved['update']
            if self.crawler.page_type == 'main':
                self.crawler.stats['saved'] += amount
            self.saved_total += amount
            self.applied.add(page)
            self.events.append({'stage': 'save', 'page': page, 'status': 'saved', 'rows': amount})
            self.persist()
