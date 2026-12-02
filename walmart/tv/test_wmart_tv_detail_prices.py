import unittest

from walmart.tv.wmart_tv_next_data import parse_detail_product


class DetailPriceTest(unittest.TestCase):
    def prices(self, section, current=798, extra=None):
        product = {'usItemId': '5373842536', 'priceInfo': {'currentPrice': {'price': current}, **(extra or {})}}
        data = {'props': {'pageProps': {'initialData': {'data': {'product': product}}}}}
        parsed = parse_detail_product(data, section)
        return tuple(parsed[key] for key in ('final_sku_price', 'original_sku_price', 'savings'))

    box = ('<div class="flex buy-box-column"><section><span data-seo-id="hero-price">Now $798.00</span>'
           '<span data-seo-id="strike-through-price">$999.99</span>'
           '<div data-testid="dollar-saving">You save $201.99</div></section></div>')

    def test_selected_offer_with_discount_shown_only_in_html(self):
        self.assertEqual(self.prices(self.box), ('$798.00', '$999.99', '$201.99'))

    def test_rejects_other_prices_and_unrelated_or_ambiguous_sections(self):
        for page in (self.box.replace('798.00', '848.00'), self.box.replace('buy-box-column', 'sticky-buy-box-column'),
                     self.box.replace('buy-box-column', 'recommendations'), self.box + self.box,
                     self.box.replace('201.99', '151.99'), '<section>Was $999.99</section>'):
            with self.subTest(page=page):
                self.assertEqual(self.prices(page), ('$798.00', None, None))

    def test_conflicting_comparison_price_preserves_json(self):
        self.assertEqual(self.prices(self.box, extra={'wasPrice': {'price': 899}}),
                         ('$798.00', '$899.00', None))
