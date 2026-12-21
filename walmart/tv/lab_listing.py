"""Stage contiguous Walmart listing rows for a new batch."""
import json
import os
import tempfile
from pathlib import Path

from walmart.tv.listing_quota import last_page, page_signature


class ListingPass:
    def __init__(self, crawler, state_path):
        self.crawler = crawler
        self.state_path = Path(state_path)
        self.pages = {}
        self.applied = set()
        self.saved_total = 0
        self.events = []
        self.confirmed_end = None
        self.read_only = self.state_path.exists()
        if self.read_only:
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
        # Restored pages supply location context only. DB validation determines eligibility.
        self.saved_total = state.get('saved_total', 0)
        self.applied = set(state.get('applied') or [])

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
            max_page = last_page(result.get('next_data'))
            return {'status': 'ok', 'records': rows, 'source': result.get('source'),
                    'zip': metadata.get('location_zip'), 'max_page': max_page,
                    'attempts': result.get('attempts') or []}
        except Exception as exc:
            return {'status': 'failed', 'records': [], 'error': type(exc).__name__, 'attempts': []}

    def collect_primary(self):
        if self.read_only:
            raise RuntimeError('Existing listings cannot be extended')
        target = self.crawler.test_count if self.crawler.test_mode else self.crawler.max_products
        page = 1
        seen_pages = set()
        while self.saved_total < target:
            result = self.fetch(page, 'primary')
            signature = page_signature(result.get('records') or [])
            limit = result.get('max_page')
            if result['status'] == 'ok':
                if not signature or signature in seen_pages:
                    result.update(status='failed', reason='empty_or_repeated_page')
                elif limit is not None and page > limit:
                    result.update(status='failed', reason='pagination_end_conflict')
                elif limit == page:
                    self.confirmed_end = page
            self.pages[page] = result
            self.events.append({'stage': 'primary', 'page': page, 'status': result['status']})
            self.persist()
            if result['status'] != 'ok':
                break
            seen_pages.add(signature)
            # Count committed rows, not estimates from an extra pass over earlier pages.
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
            if self.confirmed_end is not None:
                break
            page += 1
