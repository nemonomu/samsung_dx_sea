"""Publish SEA TV batch progress independently of crawler output and retries."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from uuid import uuid4


_SOURCES = {
    'TV': ('tv_retail_com', 'crawl_datetime'),
    'REF': ('ref_retail_com', 'crawl_strdatetime'),
    'LDY': ('ldy_retail_com', 'crawl_strdatetime'),
    'LDY_DRYER': ('ldy_dryer_retail', 'crawl_datetime'),
}


class CollectionReceipt:
    def __init__(self, retailer, batch_id, connect, resumed=False, *, product='TV',
                 source_day=None, expected=None):
        self.retailer, self.batch_id, self.connect = retailer, batch_id, connect
        self.product, self.expected = product, expected
        self.started = datetime.now(timezone.utc)
        self.stop = Event()
        self.thread = self.file = None
        root = os.getenv('DX_DDAY_RECEIPTS_DIR')
        if not root:
            return
        try:
            if source_day is None:
                rows = self.read_counts()
                if len(rows) > 1 or (resumed and (not rows or not rows[0][1])):
                    return
                source_day = rows[0][0]
            self.day = date.fromisoformat(source_day)
            folder = Path(root) / str(self.day) / f'SEA-{product}-{retailer.casefold()}.attempts'
            folder.mkdir(parents=True, exist_ok=True)
            self.file = folder / f'{uuid4().hex}.json'
            self.write_running()
            thread = Thread(target=self.heartbeat, daemon=True)
            thread.start()
            self.thread = thread
        except Exception as exc:
            print(f'[MONITORING] Collection receipt unavailable: {type(exc).__name__}')

    def read_counts(self):
        table, column = _SOURCES[self.product]
        connection = self.connect()
        try:
            connection.set_session(readonly=True)
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '2000ms'")
                cursor.execute(f"""
                    SELECT LEFT(BTRIM(CAST({column} AS TEXT)), 10), COUNT(*),
                           COUNT(main_rank), COUNT(bsr_rank)
                    FROM public.{table}
                    WHERE batch_id = %s AND LOWER(BTRIM(account_name)) = LOWER(%s)
                    GROUP BY 1
                """, (self.batch_id, self.retailer))
                rows = cursor.fetchall()
                if not rows and self.expected is None:
                    cursor.execute("SELECT LEFT(CAST(CURRENT_TIMESTAMP AS TEXT), 10)")
                    rows = [(cursor.fetchone()[0], 0, 0, 0)]
                return rows
        finally:
            connection.close()

    def write(self, **outcome):
        temporary = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.file.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(dict(country='SEA', product=self.product, retailer=self.retailer,
                               source_date=str(self.day), batch_id=self.batch_id,
                               started_at=self.started.isoformat(), **outcome), stream)
            temporary.replace(self.file)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def write_running(self):
        expires = datetime.now(timezone.utc) + timedelta(minutes=3)
        self.write(state='running', expires_at=expires.isoformat())

    def heartbeat(self):
        while not self.stop.wait(60):
            try:
                self.write_running()
            except OSError as exc:
                print(f'[MONITORING] Collection heartbeat unavailable: {type(exc).__name__}')

    def close(self, *, complete=False):
        if self.thread is None:
            return
        self.stop.set()
        self.thread.join()
        try:
            now = datetime.now(timezone.utc).isoformat()
            if complete:
                rows = self.read_counts()
                if len(rows) == 1 and rows[0][0] == str(self.day):
                    _, count, main, bsr = rows[0]
                    if self.expected is None or (count, main, bsr) == self.expected:
                        self.write(state='committed', outcome='loaded' if count else 'empty', completed_at=now,
                                   count=count, main_count=main, bsr_count=bsr)
                        return
            self.write(state='unconfirmed', completed_at=now)
        except Exception as exc:
            print(f'[MONITORING] Collection result unavailable: {type(exc).__name__}')

    def __enter__(self):
        return self

    def __exit__(self, kind, _value, _traceback):
        self.close(complete=kind is None)


def atomic_collection_receipt(retailer, product, table, rows, connect):
    """Wrap the final transaction once a complete production output is known."""
    if product not in _SOURCES or not os.getenv('DX_DDAY_RECEIPTS_DIR') or not rows:
        return nullcontext()
    expected_table, column = _SOURCES[product]
    if table.removeprefix('public.') != expected_table:
        return nullcontext()
    dates = {str(row.get(column) or '')[:10] for row in rows}
    batches = {row.get('batch_id') for row in rows}
    if (len(dates) != 1 or len(batches) != 1 or not next(iter(batches))
            or any(row.get('account_name') != retailer for row in rows)):
        return nullcontext()
    counts = (len(rows), *(sum(row.get(rank) not in (None, '') for row in rows)
                           for rank in ('main_rank', 'bsr_rank')))
    return CollectionReceipt(retailer, next(iter(batches)), connect, product=product,
                             source_day=next(iter(dates)), expected=counts)


def tv_collection_receipt(retailer, batch_id, *, resumed=False):
    def connect():
        import psycopg2
        from config import DB_CONFIG

        options = {**DB_CONFIG, 'connect_timeout': 3}
        options.setdefault('database', 'postgres')
        return psycopg2.connect(**options)

    return CollectionReceipt(retailer, batch_id, connect, resumed=resumed)
