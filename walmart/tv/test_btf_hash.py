"""BTF persisted-query hash discovery without a hard-coded value."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from walmart.tv import btf_hash

H1, H2 = 'a' * 64, 'b' * 64
HTML = ('<script src="https://cdn/x/_next/static/chunks/11111-aaa.js"></script>'
        '<script src="/_next/static/chunks/69665-bbb.js" defer></script>'
        '<script src="https://cdn/x/_next/static/chunks/22222.ccc.js"></script>')
BUNDLE = 'x;let s={type:"query",name:"ItemByIdBtf",hash:"%s"};var c=1'


class HashTests(unittest.TestCase):
    def setUp(self):
        btf_hash._memory.clear(); btf_hash._failed_builds.clear()
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / 'cache.json'
        patcher = patch.dict(os.environ, {}, clear=False); patcher.start(); self.addCleanup(patcher.stop)
        os.environ.pop('WALMART_TV_BTF_HASH', None)
        self.data = {'buildId': 'build1', 'assetPrefix': 'https://cdn/x'}

    def test_finds_hash_in_the_chunk_and_caches_by_build(self):
        calls = []
        def fetch(url):
            calls.append(url)
            return BUNDLE % H1 if '69665' in url else 'nothing here'
        self.assertEqual(btf_hash.resolve(self.data, HTML, fetch_text=fetch, path=self.path), (H1, 'discovered'))
        self.assertEqual(json.loads(self.path.read_text())['chunk'], '69665')
        downloaded = len(calls)
        btf_hash._memory.clear()
        self.assertEqual(btf_hash.resolve(self.data, HTML, fetch_text=fetch, path=self.path), (H1, 'cache'))
        self.assertEqual(len(calls), downloaded)  # second resolve read the disk cache, no chunk download

    def test_new_build_rescans_and_tries_the_previous_chunk_first(self):
        self.path.write_text(json.dumps({'buildId': 'old', 'hash': H1, 'chunk': '69665'}))
        order = []
        def fetch(url):
            order.append(url.rsplit('/', 1)[-1])
            return BUNDLE % H2 if '69665' in url else 'x'
        got = btf_hash.resolve({**self.data, 'buildId': 'build2'}, HTML, fetch_text=fetch, path=self.path)
        self.assertEqual(got, (H2, 'discovered'))
        self.assertEqual(order, ['69665-bbb.js'])

    def test_refresh_ignores_the_cache(self):
        self.path.write_text(json.dumps({'buildId': 'build1', 'hash': H1, 'chunk': '69665'}))
        got = btf_hash.resolve(self.data, HTML, fetch_text=lambda u: BUNDLE % H2, path=self.path, refresh=True)
        self.assertEqual(got, (H2, 'discovered'))

    def test_env_override_wins_and_nothing_is_fetched(self):
        os.environ['WALMART_TV_BTF_HASH'] = H2
        got = btf_hash.resolve(self.data, HTML, fetch_text=lambda u: 1 / 0, path=self.path)
        self.assertEqual(got, (H2, 'env'))

    def test_failed_discovery_uses_fallback_once_per_build(self):
        calls = []
        def fetch(url):
            calls.append(url); raise RuntimeError('cdn down')
        self.assertEqual(btf_hash.resolve(self.data, HTML, fetch_text=fetch, path=self.path),
                         (btf_hash.FALLBACK_HASH, 'fallback'))
        n = len(calls)
        btf_hash.resolve(self.data, HTML, fetch_text=fetch, path=self.path)
        self.assertEqual(len(calls), n)

    def test_chunk_urls_resolve_relative_paths_and_dedupe(self):
        urls = btf_hash.chunk_urls(HTML + HTML, 'https://cdn/x')
        self.assertEqual(len(urls), 3)
        self.assertIn('https://cdn/x/_next/static/chunks/69665-bbb.js', urls)


if __name__ == '__main__':
    unittest.main()
