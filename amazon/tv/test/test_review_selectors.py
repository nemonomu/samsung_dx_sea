import ast
from pathlib import Path
import traceback
import unittest
from unittest.mock import Mock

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
                            {'get_chain_xpaths', 'safe_extract_join'}, {})
        amazon = load_methods('common/amazon_base.py', 'AmazonBaseCrawler',
                              {'extract_reviews_from_detail_page', 'extract_reviews_with_retry', 'is_review_gated', 'REVIEW_GATE_MARKERS'},
                              {'traceback': traceback, 'html': html, 'time': Mock()})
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

    def test_mixed_cards_deduplicate_nodes_not_equal_text_and_limit_after_blanks(self):
        template = '<div data-hook="{}"><div data-hook="reviewRichContentContainer"><p>{}</p></div></div>'
        cards = template.format('reviewContainer', 'Great tv') + template.format('reviewContainer', '')
        cards += '<div id="customerReviews"><div data-hook="review"><div data-hook="reviewTextContainer"><p>Great tv</p></div></div></div>'
        cards += ''.join(template.format('mobley-review-content', i) for i in range(10))
        text, count = self.crawler.extract_reviews_from_detail_page(html.fromstring(cards), 8)
        self.assertEqual(count, 8)
        self.assertTrue(text.startswith('review1 - Great tv ||| review2 - Great tv ||| review3 - 0'))
        self.assertTrue(text.endswith('review8 - 5'))
        self.assertEqual(self.crawler.extract_reviews_from_detail_page(html.fromstring(cards), 20), (text, 8))

    def test_backfill_uses_both_live_layouts_and_deduplicates_review_ids(self):
        source = ROOT / 'amazon/tv/amazon_tv_dt_update_uc.py'
        fn = next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
                  if isinstance(n, ast.FunctionDef) and n.name == 'extract_reviews')
        ns = {'By': Mock(), 'WebDriverException': RuntimeError}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
        driver = Mock()
        cards = [Mock() for _ in range(11)]
        for i, card in enumerate(cards):
            card.get_attribute.return_value = str(max(0, i - 1))
            card.find_elements.return_value = [Mock(text=f'Body {i}')]
        driver.find_elements.side_effect = [cards[:1], [], [], cards[1:]]
        driver.execute_script.side_effect = lambda _, nodes: nodes
        paths = {k:v['xpath'] for k,v in self.crawler.xpaths.items()}
        text, count = ns['extract_reviews'](driver, paths, 20)
        self.assertEqual(count, 8)
        self.assertNotIn('Body 1 ', text)
        self.assertTrue(text.endswith('review8 - Body 8'))

    def test_partial_render_retries_without_losing_confirmed_text(self):
        one = '<div data-hook="reviewContainer"><div data-hook="reviewRichContentContainer"><p>Great tv</p></div></div>'
        for later, expected in ((one * 8, 8), ('<div/>', 1)):
            self.crawler.page = Mock(html=later)
            _, count, gated = self.crawler.extract_reviews_with_retry(html.fromstring(one), 8, one)
            self.assertEqual((count, gated), (expected, False))
            self.crawler.page.run_js.assert_called_once()

    def test_login_gate_and_normal_page(self):
        self.assertTrue(self.crawler.is_review_gated('Sign in to see customer reviews.'))
        self.assertTrue(self.crawler.is_review_gated('reviews require account verification'))
        self.assertFalse(self.crawler.is_review_gated('Customers say this television is excellent.'))


if __name__ == '__main__':
    unittest.main()
