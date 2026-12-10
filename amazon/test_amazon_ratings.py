import sys
import unittest
from pathlib import Path

from lxml import html

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.amazon_base import AmazonBaseCrawler


class RatingExtractionTests(unittest.TestCase):
    def setUp(self):
        self.crawler = AmazonBaseCrawler.__new__(AmazonBaseCrawler)
        self.crawler.xpaths = {}

    def count(self, markup):
        return self.crawler.extract_count_of_star_rating(html.fromstring(markup), 'count_of_star_ratings')

    def test_current_amazon_dom(self):
        tree = html.fromstring('''<div id="customerReviews"><span data-testid="ratings-histogram-rating-value">5.0</span><span data-testid="ratings-histogram-global-ratings">1 global rating</span></div>''')
        self.assertEqual(self.crawler.extract_count_of_star_rating(tree, 'count_of_star_ratings'), '1')
        self.assertEqual(self.crawler.extract_star_rating(tree, 'star_rating'), '5.0')

    def test_singular_plural_and_grouped_counts(self):
        for text, expected in [('1 global rating', '1'), ('2 global ratings', '2'), ('3,352 global ratings', '3,352')]:
            with self.subTest(text=text):
                self.assertEqual(self.count(f'<div id="customerReviews"><span data-testid="ratings-histogram-global-ratings">{text}</span></div>'), expected)

    def test_legacy_and_header_fallbacks(self):
        self.assertEqual(self.count('<div id="customerReviews"><span data-hook="total-review-count">42 global ratings</span></div>'), '42')
        self.assertEqual(self.count('<span id="acrCustomerReviewText">(1)</span>'), '1')

    def test_missing_count_does_not_use_histogram_percentages(self):
        self.assertIsNone(self.count('<div id="customerReviews">5 stars 100%</div>'))

    def test_existing_configured_selector_takes_precedence(self):
        self.crawler.xpaths = {'count_of_star_ratings': {'xpath': "//*[@id='configured']/text()"}}
        self.assertEqual(self.count('<div><span id="configured">22 global ratings</span><span id="acrCustomerReviewText">(9)</span></div>'), '22')


if __name__ == '__main__':
    unittest.main()
