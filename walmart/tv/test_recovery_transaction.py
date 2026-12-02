"""Verify saved-detail recovery does not commit a master-only update."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from walmart.tv import lab_saved_full
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler


class RecoveryTransactionTest(unittest.TestCase):
    def run_case(self, rowcount=1, master=True, saved_prices=None, backup_prices=None):
        url = 'https://www.walmart.com/ip/tv/123'
        product = {'product_url': url}
        candidate = {'item': '123', 'product_url': url, 'final_sku_price': '$10',
                     '_detail_location_zip': '11581', '_detail_source': 'zenrows_static'}
        old = {'item': '123', 'product_url': url, 'final_sku_price': None}
        if saved_prices:
            old.update(saved_prices)
        if backup_prices:
            candidate.update(backup_prices)
        crawler = MagicMock()
        crawler._money_amount.side_effect = WalmartTVDetailCrawler._money_amount
        crawler.EXTRACTED_FIELDS = list(old)
        crawler._upsert_item_mst_once.return_value = master
        crawler._has_required_price.return_value = True
        cursor = MagicMock()
        cursor.rowcount = rowcount
        connection = MagicMock()
        connection.cursor.return_value = cursor
        queue = MagicMock()
        queue.entries.return_value = [(product, {})]
        candidates = MagicMock()
        candidates.read.return_value = candidate
        listing_row = tuple(product.get(field) for field in lab_saved_full.LIST_FIELDS)
        old_row = tuple(old[field] for field in crawler.EXTRACTED_FIELDS)
        integrated = SimpleNamespace(batch_id='w_20261130_120000', _lab_transport=MagicMock())
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(lab_saved_full, 'FullMissQueue', return_value=queue), \
             patch.object(lab_saved_full, 'PartialQueue', return_value=candidates), \
             patch.object(lab_saved_full, 'WalmartTVDetailCrawler', return_value=crawler), \
             patch.object(lab_saved_full, '_read_one', side_effect=[[listing_row], [old_row]]), \
             patch.object(lab_saved_full, '_valid_detail', return_value=True):
            result = lab_saved_full.recover_saved_full(integrated, connection, tmp, {url: '11581'})
        return result, connection, crawler

    def test_changed_detail_rolls_back_before_master_write(self):
        result, connection, crawler = self.run_case(rowcount=0)
        self.assertEqual(result[0]['status'], 'failed')
        connection.rollback.assert_called()
        connection.commit.assert_not_called()
        crawler._upsert_item_mst_once.assert_not_called()

    def test_master_failure_rolls_back_detail_write(self):
        result, connection, crawler = self.run_case(master=False)
        self.assertEqual(result[0]['status'], 'failed')
        connection.rollback.assert_called()
        connection.commit.assert_not_called()
        self.assertFalse(crawler._upsert_item_mst_once.call_args.kwargs['commit'])

    def test_both_updates_commit_together(self):
        result, connection, crawler = self.run_case()
        self.assertEqual(result[0]['status'], 'recovered')
        connection.commit.assert_called_once()
        self.assertFalse(crawler._upsert_item_mst_once.call_args.kwargs['commit'])

    def test_saved_discount_recovered_only_with_matching_offer_price(self):
        saved = dict(final_sku_price='$798', original_sku_price=None, savings=None)
        backup = dict(final_sku_price='$798.00', original_sku_price='$999.99', savings='$201.99')
        _, connection, _ = self.run_case(saved_prices=saved, backup_prices=backup)
        args = connection.cursor.return_value.execute.call_args.args[1]
        self.assertEqual(args[2:5], ['$798', '$999.99', '$201.99'])
        for other_price in ('$848', None):
            with self.subTest(price=other_price):
                _, connection, _ = self.run_case(saved_prices=saved,
                                                 backup_prices=dict(backup, final_sku_price=other_price))
                connection.cursor.return_value.execute.assert_not_called()


if __name__ == '__main__':
    unittest.main()
