"""Offline coverage for Walmart TV fulfillment badges on listing pages."""
import unittest

from lxml import html

from walmart.tv.wmart_tv_next_data import parse_listing_card_element, parse_listing_products


def listing(*members):
    item = {
        "name": "TV", "canonicalUrl": "/ip/12345",
        "badges": {"groupsV2": [{"members": list(members)}]},
    }
    stack = {"title": "Results for TV", "items": [item]}
    data = {"props": {"pageProps": {"initialData": {"searchResult": {"itemStacks": [stack]}}}}}
    return parse_listing_products(data, account_name="Walmart", page_type="main",
                                  page_number=1, calendar_week=None, batch_id="test")[0]


def badge(code, *texts):
    return {"memId": code, "content": [{"type": "TEXT", "value": text} for text in texts]}


class ListingAvailabilityTests(unittest.TestCase):
    def test_express_and_shipping_without_free(self):
        pickup = badge("L1051", "Pickup as soon as", "1 hour")
        pickup["content"].insert(0, {"type": "ICON", "value": None, "contDesc": "Express"})
        row = listing(pickup, badge("L1052", "Delivery as soon as", "13 mins"),
                      badge("L1053", "Shipping, arrives", "in 3+ days"))
        self.assertEqual(row["pick_up_availability"], "1 hour")
        self.assertEqual(row["fastest_delivery"], "in 3+ days")
        self.assertEqual(row["delivery_availability"], "13 mins")

    def test_original_labels_are_preserved(self):
        for pickup, shipping in (("Free pickup as soon as", "Free shipping, arrives"),
                                 ("Free pickup", "Free shipping")):
            with self.subTest(pickup=pickup, shipping=shipping):
                row = listing(badge("L1051", pickup, "7am"), badge("L1053", shipping, "tomorrow"))
                self.assertEqual(row["pick_up_availability"], "7am")
                self.assertEqual(row["fastest_delivery"], "tomorrow")

    def test_inline_values_and_html_fallback(self):
        row = listing(badge("L1051", "Pickup as soon as 1 hour"),
                      badge("L1053", "Shipping, arrives Tue, Dec 22"))
        card = html.fromstring('<div><a href="/ip/12345">TV</a>'
                               '<div><span>Pickup as soon as</span><b>1 hour</b></div>'
                               '<div><span>Shipping, arrives</span><b>Tue, Dec 22</b></div></div>')
        for product in (row, parse_listing_card_element(card)):
            self.assertEqual(product["pick_up_availability"], "1 hour")
            self.assertEqual(product["fastest_delivery"], "Tue, Dec 22")
            self.assertIsNone(product["delivery_availability"])

    def test_missing_time_does_not_reuse_delivery(self):
        row = listing(badge("L1051", "Pickup at a", "nearby store"),
                      badge("L1053", "Shipping, arrives"),
                      badge("L1052", "Delivery as soon as", "13 mins"))
        self.assertIsNone(row["pick_up_availability"])
        self.assertIsNone(row["fastest_delivery"])
        self.assertEqual(row["delivery_availability"], "13 mins")
