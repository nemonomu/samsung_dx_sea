import ast
from pathlib import Path
import traceback
import unittest

from lxml import html


ROOT = Path(__file__).resolve().parents[3]


def load_methods(filename, class_name, names, namespace):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    selected = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.Assign))
                and (isinstance(n, ast.FunctionDef) and n.name in names
                     or isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets))]
    module = ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(
        name=class_name, bases=[], keywords=[], body=selected, decorator_list=[])], type_ignores=[]))
    exec(compile(module, str(ROOT / filename), 'exec'), namespace)
    return namespace[class_name]


class ReviewSelectorTests(unittest.TestCase):
    def setUp(self):
        base = load_methods('common/base_crawler.py', 'BaseCrawler',
                            {'safe_extract_chain_list', 'safe_extract_join'}, {})
        amazon = load_methods('common/amazon_base.py', 'AmazonBaseCrawler',
                              {'extract_reviews_from_detail_page', 'is_review_gated', 'REVIEW_GATE_MARKERS'},
                              {'traceback': traceback})
        class Crawler(amazon, base):
            pass
        self.crawler = Crawler()
        self.crawler.xpaths = {
            'review_container': {'xpath': "//div[@data-hook='reviewContainer']"},
            'review_content': {'xpath': ".//div[@data-hook='reviewRichContentContainer']//p"},
            'review_container_fallback1': {'xpath': "//div[@id='customerReviews']//*[@data-hook='review']"},
            'review_content_fallback1': {'xpath': ".//*[@data-hook='reviewTextContainer']//p"},
            'review_container_fallback2': {'xpath': "//div[@data-hook='review']"},
            'review_content_fallback2': {'xpath': ".//*[@data-hook='reviewTextContainer']//p"},
            'review_container_fallback3': {'xpath': "//div[@data-hook='mobley-review-content']"},
            'review_content_fallback3': {'xpath': ".//div[@data-hook='reviewRichContentContainer']//p"},
        }

    def test_new_and_existing_cards_and_empty_page(self):
        for hook in ('reviewContainer', 'mobley-review-content'):
            with self.subTest(hook=hook):
                tree = html.fromstring(f'<div data-hook="{hook}"><div data-hook="reviewRichContentContainer"><p>Good TV</p></div></div>')
                self.assertEqual(self.crawler.extract_reviews_from_detail_page(tree), ('review1 - Good TV', 1))
        self.assertEqual(self.crawler.extract_reviews_from_detail_page(html.fromstring('<div>No reviews</div>')), (None, 0))

    def test_login_gate_and_normal_page(self):
        self.assertTrue(self.crawler.is_review_gated('Sign in to see customer reviews.'))
        self.assertTrue(self.crawler.is_review_gated('reviews require account verification'))
        self.assertFalse(self.crawler.is_review_gated('Customers say this television is excellent.'))


if __name__ == '__main__':
    unittest.main()
