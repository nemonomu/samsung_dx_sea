"""Collect details from pages held behind a listing gap without inventing ranks."""
import json
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.wmart_tv_next_data import item_id_from_url


def unranked_candidates(listing_passes, connection, batch_id):
    cursor = connection.cursor()
    try:
        cursor.execute('SELECT product_url FROM wmart_tv_product_list WHERE account_name = %s AND batch_id = %s',
                       ('Walmart', batch_id))
        known = {str(item_id_from_url(row[0]) or '') for row in cursor.fetchall()}
    finally:
        cursor.close()
    candidates = []
    for kind in ('main', 'bsr'):
        listing = listing_passes.get(kind)
        if listing is None or listing.saved_total >= listing.crawler.max_products:
            continue
        for page, result in sorted(listing.pages.items()):
            if page in listing.applied or result.get('status') != 'ok':
                continue
            for raw in result.get('records') or []:
                url = raw.get('product_url') or ''
                item = str(item_id_from_url(url) or '')
                if not item or item in known:
                    continue
                name = raw.get('retailer_sku_name') or ''
                if listing.crawler.find_excluded_keyword(name, listing.crawler.preowned_keywords):
                    continue
                known.add(item)
                if listing.crawler.is_product_excluded(item):
                    continue
                product = dict(raw)
                product['main_rank'] = None
                product['bsr_rank'] = None
                candidates.append(product)
    return candidates


def collect_staged(integrated, products, output, *, write_state, listing_context=None):
    """Run the original detail worker on held rows and retain results outside final tables."""
    state_path = output / 'unranked_details.json'
    cache = {}
    if state_path.exists():
        previous = json.loads(state_path.read_text(encoding='utf-8'))
        if previous.get('batch_id') != integrated.batch_id or not isinstance(previous.get('items'), dict):
            raise ValueError('staged detail checkpoint scope mismatch')
        cache = previous['items']
    if not products:
        return cache
    detail = WalmartTVDetailCrawler(batch_id=integrated.batch_id, test_mode=False)
    detail._lab_transport = integrated._lab_transport
    detail._lab_listing_zips = listing_context or {}
    detail.detail_next_data_workers = 1
    detail.save_recovery_dir = output / 'save_recovery'
    if not detail.initialize():
        raise RuntimeError('staged detail initialization failed')
    def save(index, product, result):
        cache[product['product_url']] = {'status': 'ok', 'row': result}
        write_state(state_path, {'batch_id': integrated.batch_id, 'items': cache})

    def save_miss(index, product, entry):
        url = product.get('product_url')
        if url:
            cache[url] = {'status': 'failed', 'reason': entry.get('reason') or 'unknown',
                          'diagnostics': [{'stage': item.get('stage')} for item in entry.get('diagnostics') or []]}
            write_state(state_path, {'batch_id': integrated.batch_id, 'items': cache})

    try:
        indexed = [(index, product) for index, product in enumerate(products, 1)
                   if product['product_url'] not in cache]
        for start in range(0, len(indexed), detail.detail_next_data_chunk_size):
            detail._collect_detail_initial_parallel(
                indexed[start:start + detail.detail_next_data_chunk_size], on_result=save, on_miss=save_miss,
            )
        return cache
    finally:
        detail._close_browser_renderer()
        if detail.db_conn and not detail.db_conn.closed:
            detail.db_conn.close()
