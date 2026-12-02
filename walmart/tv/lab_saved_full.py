"""Resume full-detail failures already saved as listing-only rows in the local test DB."""
from pathlib import Path
import re

from walmart.tv.lab_full_miss import FullMissQueue
from walmart.tv.lab_partial_recovery import PartialQueue
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.wmart_tv_next_data import build_review_url, normalize_int

LIST_FIELDS = ('retailer_sku_name', 'final_sku_price', 'original_sku_price', 'offer',
               'pick_up_availability', 'fastest_delivery', 'delivery_availability', 'sku_status',
               'available_quantity_for_purchase', 'inventory_status', 'main_rank', 'bsr_rank',
               'product_url', 'calendar_week', 'crawl_datetime', 'page_type')
REVIEW_FIELDS = {'count_of_reviews', 'star_rating', 'count_of_star_ratings', 'detailed_review_content'}
PRICE_FIELDS = {'final_sku_price', 'original_sku_price', 'savings'}


def _read_one(connection, sql, values):
    cursor = connection.cursor()
    try:
        cursor.execute(sql, values)
        return cursor.fetchall()
    finally:
        cursor.close()


def _valid_detail(crawler, candidate):
    if not str(candidate.get('item') or '').isdigit():
        return False
    price = candidate.get('final_sku_price')
    if price is not None and str(price).strip() and not crawler._has_required_price(price):
        return False
    final = crawler._money_amount(price)
    original = crawler._money_amount(candidate.get('original_sku_price'))
    if final is not None and original is not None and final > original:
        return False
    counts = []
    for field in ('count_of_reviews', 'count_of_star_ratings'):
        raw = candidate.get(field)
        parsed = normalize_int(raw)
        if raw is not None and str(raw).strip() and parsed is None:
            return False
        counts.append(parsed)
    reviews, ratings = counts
    if reviews is not None and ratings is not None and reviews > ratings:
        return False
    star = ' '.join(str(candidate.get('star_rating') or '').split())
    if star.lower() == 'no ratings yet':
        return reviews in (None, 0) and ratings in (None, 0)
    if star:
        if not re.fullmatch(r'\d+(?:\.\d)?', star):
            return False
        if not 0 <= float(star) <= 5 or (ratings is not None and ratings <= 0):
            return False
    return True


def recover_saved_full(integrated, connection, output, listing_context, *, only_urls=None):
    root = Path(output) / 'save_recovery'
    queue = FullMissQueue(root / 'lab_full_misses', integrated.batch_id)
    candidates = PartialQueue(root / 'lab_full_candidates', integrated.batch_id)
    crawler = WalmartTVDetailCrawler(batch_id=integrated.batch_id, test_mode=False)
    crawler._lab_transport = integrated._lab_transport
    crawler._lab_listing_zips = listing_context
    crawler.db_conn = connection
    results = []
    for identity, entry in queue.entries():
        if identity is None:
            results.append({'status': 'snapshot_invalid', **entry})
            continue
        url = identity['product_url']
        if only_urls is not None and url not in only_urls:
            continue
        try:
            matches = _read_one(connection, 'SELECT ' + ', '.join(LIST_FIELDS) + ''' FROM wmart_tv_product_list
                WHERE account_name = %s AND batch_id = %s AND product_url = %s LIMIT 2''',
                ('Walmart', integrated.batch_id, url))
            if len(matches) != 1:
                results.append({'url': url, 'status': 'listing_identity_unverified'})
                continue
            product = dict(zip(LIST_FIELDS, matches[0]))
            product['account_name'] = 'Walmart'
            fields = crawler.EXTRACTED_FIELDS
            saved_rows = _read_one(connection, 'SELECT ' + ', '.join(fields) + ''' FROM tv_retail_com
                WHERE account_name = %s AND batch_id = %s AND product_url = %s LIMIT 2''',
                ('Walmart', integrated.batch_id, url))
            if not saved_rows:
                results.append({'url': url, 'status': 'awaiting_original_save'})
                continue
            if len(saved_rows) != 1:
                results.append({'url': url, 'status': 'saved_identity_conflict'})
                continue
            previous = dict(zip(fields, saved_rows[0]))
            candidate = candidates.read(product)
            fresh_candidate = candidate is None
            if candidate is None:
                specs = crawler.load_mst_specs_cache([product])
                _, candidate, error, reason, diagnostics = crawler._crawl_detail_next_data_worker(1, product, specs, True)
                if not candidate or candidate.get('_detail_source') not in ('zenrows_static', 'zenrows_js'):
                    results.append({'url': url, 'status': 'unresolved', 'reason': reason or 'backup_invalid',
                                    'error': type(error).__name__ if error else None})
                    continue
            if str(candidate.get('item') or '') != str(previous.get('item') or ''):
                results.append({'url': url, 'status': 'product_identity_conflict'})
                continue
            expected_zip = listing_context.get(url)
            if not expected_zip or candidate.get('_detail_location_zip') != expected_zip:
                results.append({'url': url, 'status': 'location_mismatch_or_unverified'})
                continue
            if not _valid_detail(crawler, candidate):
                results.append({'url': url, 'status': 'backup_values_invalid'})
                continue
            if fresh_candidate:
                candidates.add(product, candidate)
            normalized = dict(candidate)
            crawler._normalize_detail_fields(normalized)
            review_conflict = any(previous.get(field) not in (None, '') and normalized.get(field) not in (None, '')
                                  and str(previous[field]) != str(normalized[field])
                                  for field in REVIEW_FIELDS - {'detailed_review_content'})
            # Do not combine a saved offer's prices with a different or unpriced recovery offer.
            price_conflict = any(previous.get(field) not in (None, '')
                                 and (field == 'final_sku_price' or normalized.get(field) not in (None, ''))
                                 and crawler._money_amount(previous[field]) != crawler._money_amount(normalized.get(field))
                                 for field in PRICE_FIELDS)
            updated = dict(previous)
            for field in fields:
                if previous.get(field) not in (None, '') or normalized.get(field) in (None, ''):
                    continue
                if field in REVIEW_FIELDS and review_conflict:
                    continue
                if field in PRICE_FIELDS and price_conflict:
                    continue
                updated[field] = normalized[field]
            if updated != previous:
                assignments = ', '.join(field + ' = %s' for field in fields)
                conditions = ' AND '.join(field + ' IS NOT DISTINCT FROM %s' for field in fields)
                cursor = connection.cursor()
                try:
                    cursor.execute(f'''UPDATE tv_retail_com SET {assignments}
                        WHERE account_name = %s AND batch_id = %s AND product_url = %s AND {conditions}''',
                        [*(updated[field] for field in fields), 'Walmart', integrated.batch_id, url,
                         *(previous[field] for field in fields)])
                    if cursor.rowcount != 1:
                        connection.rollback()
                        raise ValueError('saved row changed during recovery')
                finally:
                    cursor.close()
            if not crawler._upsert_item_mst_once(candidate, commit=False):
                raise ValueError('master save failed')
            connection.commit()
            unresolved = (review_conflict or bool(candidate.get('_review_mismatch'))
                          or any(str(error.get('stage') or '').startswith('review_')
                                 for error in candidate.get('_fast_errors') or [])
                          or not crawler._has_required_price(updated.get('final_sku_price')))
            if not unresolved:
                queue.complete(product)
                candidates.complete(product)
            elif review_conflict:
                # Preserve the rejected candidate as evidence; a later attempt may observe the same summary.
                candidates.complete(product)
            elif crawler._has_required_price(updated.get('final_sku_price')):
                failed_pages = []
                for error in candidate.get('_fast_errors') or []:
                    match = re.fullmatch(r'review_page(\d+)_next_data', str(error.get('stage') or ''))
                    if match:
                        failed_pages.append(build_review_url(candidate['item'], int(match.group(1)), url))
                if failed_pages:
                    partial = dict(candidate)
                    partial.update(updated)
                    partial['_lab_failed_urls'] = sorted(set(failed_pages))
                    partial['_lab_similar_deferred'] = False
                    PartialQueue(root / 'lab_partials', integrated.batch_id).add(product, partial)
                    queue.complete(product)
                    candidates.complete(product)
            results.append({'url': url, 'status': 'unresolved' if unresolved else 'recovered',
                            'review_conflict': review_conflict})
        except Exception as exc:
            connection.rollback()
            results.append({'url': url, 'status': 'failed', 'error': type(exc).__name__})
    return results
