"""Resume deferred fields on locally saved rows with guarded, field-only updates."""
from pathlib import Path

from walmart.tv.lab_partial_recovery import PartialQueue, recover_partial
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler

FIELDS = ('item', 'final_sku_price', 'count_of_reviews', 'star_rating', 'count_of_star_ratings',
          'detailed_review_content', 'retailer_sku_name_similar')


def _normalized(crawler, row):
    copy = dict(row)
    crawler._normalize_detail_fields(copy)
    return tuple(None if copy.get(field) is None else str(copy.get(field)) for field in FIELDS)


def recover_saved_partials(integrated, connection, output, *, only_urls=None):
    queue = PartialQueue(Path(output) / 'save_recovery' / 'lab_partials', integrated.batch_id)
    crawler = WalmartTVDetailCrawler(batch_id=integrated.batch_id, test_mode=False)
    results = []
    for product, versions in queue.entries():
        if product is None:
            results.append({'status': 'snapshot_invalid', **versions})
            continue
        url = product['product_url']
        if only_urls is not None and url not in only_urls:
            continue
        cursor = connection.cursor()
        try:
            cursor.execute('''SELECT item, final_sku_price, count_of_reviews, star_rating,
                              count_of_star_ratings, detailed_review_content, retailer_sku_name_similar
                              FROM tv_retail_com WHERE account_name = %s AND batch_id = %s
                              AND product_url = %s LIMIT 2''', ('Walmart', integrated.batch_id, url))
            saved = cursor.fetchall()
        finally:
            cursor.close()
        if not saved:
            results.append({'url': url, 'status': 'awaiting_original_save'})
            continue
        if len(saved) != 1:
            results.append({'url': url, 'status': 'saved_identity_conflict'})
            continue
        current = tuple(None if value is None else str(value) for value in saved[0])
        if not any(_normalized(crawler, version) == current for version in versions):
            results.append({'url': url, 'status': 'saved_values_conflict'})
            continue
        latest = versions[-1]
        try:
            candidate = latest
            events = []
            if latest.get('_lab_failed_urls') or latest.get('_lab_similar_deferred') or latest.get('_review_mismatch'):
                candidate, events = recover_partial(crawler, product, latest, integrated._lab_transport)
                queue.progress(product, candidate, events)
            desired = _normalized(crawler, candidate)
            if desired != current:
                if desired[:2] != current[:2]:
                    raise ValueError('confirmed core fields differ')
                cursor = connection.cursor()
                try:
                    cursor.execute('''UPDATE tv_retail_com
                        SET count_of_reviews = %s, star_rating = %s, count_of_star_ratings = %s,
                            detailed_review_content = %s, retailer_sku_name_similar = %s
                        WHERE account_name = %s AND batch_id = %s AND product_url = %s
                          AND item IS NOT DISTINCT FROM %s AND final_sku_price IS NOT DISTINCT FROM %s
                          AND count_of_reviews IS NOT DISTINCT FROM %s AND star_rating IS NOT DISTINCT FROM %s
                          AND count_of_star_ratings IS NOT DISTINCT FROM %s
                          AND detailed_review_content IS NOT DISTINCT FROM %s
                          AND retailer_sku_name_similar IS NOT DISTINCT FROM %s''',
                        (*desired[2:], 'Walmart', integrated.batch_id, url, *current))
                    if cursor.rowcount != 1:
                        raise ValueError('saved row changed during recovery')
                    connection.commit()
                finally:
                    cursor.close()
            unresolved = bool(candidate.get('_lab_failed_urls') or candidate.get('_lab_similar_deferred') or candidate.get('_review_mismatch'))
            if not unresolved:
                queue.complete(product)
            results.append({'url': url, 'status': 'unresolved' if unresolved else 'recovered', 'events': events})
        except Exception as exc:
            connection.rollback()
            results.append({'url': url, 'status': 'failed', 'error': type(exc).__name__})
    return results
