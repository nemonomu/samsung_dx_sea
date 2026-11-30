"""Persist whole-detail primary failures until recovery or explicit resolution."""
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from walmart.tv.wmart_tv_next_data import item_id_from_url
from walmart.tv.wmart_tv_save_recovery import atomic_json


class FullMissQueue:
    def __init__(self, directory, batch_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', str(batch_id or '')):
            raise ValueError('invalid batch ID')
        self.directory = Path(directory) / str(batch_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.batch_id = str(batch_id)

    def _path(self, product):
        url = product.get('product_url') or ''
        if not item_id_from_url(url):
            raise ValueError('missing product identity')
        return self.directory / (hashlib.sha256(url.encode('utf-8')).hexdigest() + '.pending.json')

    def add(self, product, reason, diagnostics, error=None):
        path = self._path(product)
        if path.exists():
            self.read(product)
            return
        record = {'version': 1, 'batch_id': self.batch_id, 'product_url': product['product_url'],
                  'reason': reason or 'unknown', 'error_type': type(error).__name__ if error else None,
                  'diagnostics': [{'stage': entry.get('stage')} for entry in diagnostics or []]}
        try:
            atomic_json(path, record)
        except FileExistsError:
            self.read(product)

    def read(self, product):
        path = self._path(product)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
        if (data.get('version') != 1 or data.get('batch_id') != self.batch_id
                or data.get('product_url') != product.get('product_url')):
            raise ValueError('full-miss checkpoint scope mismatch')
        return {'product': product, 'reason': data.get('reason') or 'unknown',
                'diagnostics': data.get('diagnostics') or [], 'error': None}

    def complete(self, product):
        path = self._path(product)
        if path.exists():
            self.read(product)
            destination = path.with_name(path.name.replace('.pending.json', f'.{uuid.uuid4().hex}.saved.json'))
            os.replace(path, destination)

    def entries(self):
        for path in sorted(self.directory.glob('*.pending.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                product = {'product_url': data.get('product_url')}
                if self._path(product) != path:
                    raise ValueError('full-miss identity mismatch')
                yield product, self.read(product)
            except Exception as exc:
                yield None, {'file': path.name, 'error': type(exc).__name__}
