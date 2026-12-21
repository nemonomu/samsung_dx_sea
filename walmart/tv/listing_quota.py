"""Shared production rules for Walmart TV listings, details and recovery."""
from dataclasses import dataclass

from walmart.tv.wmart_tv_next_data import get_initial_data, item_id_from_url


MAIN_TARGET = 300
BSR_TARGET = 100


def last_page(next_data):
    data = get_initial_data(next_data or {})
    search = data.get('searchResult') or (data.get('data') or {}).get('searchResult') or {}
    pagination = search.get('paginationV2') or {}
    value = pagination.get('maxPage') if isinstance(pagination, dict) else None
    return int(value) if str(value).isdigit() and int(value) > 0 else None


def page_signature(products):
    """Detect cycles even if the same items return in a different order."""
    return frozenset(item_id_from_url(url) or url for product in products
                     if (url := product.get('product_url')))


@dataclass(frozen=True)
class ListingCheck:
    main: int
    bsr: int
    valid: bool


def check_listings(batch_id, connection=None):
    """Read both ranks in one snapshot. An unverifiable batch cannot proceed."""
    owned = None
    try:
        if connection is None:
            from common.base_crawler import BaseCrawler
            owned = BaseCrawler()
            if not owned.connect_db():
                raise RuntimeError('listing database unavailable')
            connection = owned.db_conn
        cursor = connection.cursor()
        try:
            cursor.execute('''SELECT product_url, main_rank, bsr_rank
                              FROM wmart_tv_product_list
                              WHERE account_name = %s AND batch_id = %s''',
                           ('Walmart', batch_id))
            rows = cursor.fetchall()
        finally:
            cursor.close()
        ranks = ([], [])
        identities = set()
        valid = True
        for url, main, bsr in rows:
            key = item_id_from_url(url) or url
            if not key or key in identities:
                valid = False
            identities.add(key)
            ranked = False
            for values, rank in zip(ranks, (main, bsr)):
                if rank in (None, '', 0, '0'):
                    continue
                ranked = True
                values.append(int(rank) if str(rank).isdigit() else -1)
            valid = valid and ranked
        for values, target in zip(ranks, (MAIN_TARGET, BSR_TARGET)):
            if sorted(values) != list(range(1, target + 1)):
                valid = False
        result = ListingCheck(len(ranks[0]), len(ranks[1]), valid)
        print(f'[LISTING CHECK] batch={batch_id} MAIN={result.main}/{MAIN_TARGET} '
              f'BSR={result.bsr}/{BSR_TARGET} valid={valid}')
        if not valid:
            print('[BLOCKED] Invalid listing counts, ranks or products. '
                  'Detail and recovery disabled. Start a new batch.')
        return result
    except Exception as exc:
        print(f'[BLOCKED] Cannot verify listings for {batch_id}: {type(exc).__name__}. '
              'Detail and recovery disabled.')
        return ListingCheck(0, 0, False)
    finally:
        if owned is not None and owned.db_conn is not None:
            owned.db_conn.close()
