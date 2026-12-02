import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from walmart.tv.lab_partial_recovery import PartialQueue, recover_partial
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.lab_saved_partial import recover_saved_partials
from walmart.tv.test_wmart_tv_review_scope import FakeNextDataClient, review_next_data


class PartialRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.crawler = WalmartTVDetailCrawler.__new__(WalmartTVDetailCrawler)
        self.product = {'product_url': 'https://www.walmart.com/ip/123'}
        self.row = {'item': '123', 'final_sku_price': '$100.00', 'star_rating': '4.4',
                    'count_of_reviews': '2', 'count_of_star_ratings': '20',
                    'detailed_review_content': 'review1 - confirmed',
                    '_lab_failed_urls': ['https://www.walmart.com/reviews/product/123?page=2'],
                    '_review_mismatch': {'expected_review_bodies': 2, 'collected_review_bodies': 1}}
        self.client = Mock()
        self.client.fetch_next_data.return_value = {'next_data': {'fixture': True}, 'attempts': [{'route': 'zenrows_static'}]}

    @patch('walmart.tv.lab_partial_recovery.parse_review_page')
    def test_adds_only_failed_review_preserving_price_and_existing_text(self, parse):
        parse.return_value = {'reviews': ['confirmed', 'recovered'], 'total_review_count': '2',
                              'count_of_star_ratings': '20', 'star_rating': '4.4'}
        row, events = recover_partial(self.crawler, self.product, self.row, None, client=self.client)
        self.assertEqual(row['final_sku_price'], '$100.00')
        self.assertEqual(row['detailed_review_content'], 'review1 - confirmed ||| review2 - recovered')
        self.assertEqual(self.row['detailed_review_content'], 'review1 - confirmed')
        self.assertEqual(row['_lab_failed_urls'], [])
        self.assertNotIn('_review_mismatch', row)
        self.assertEqual(events[0]['status'], 'recovered')

    @patch('walmart.tv.lab_partial_recovery.parse_review_page')
    def test_conflicting_review_summary_is_not_merged(self, parse):
        parse.return_value = {'reviews': ['wrong'], 'total_review_count': '999',
                              'count_of_star_ratings': '20', 'star_rating': '4.4'}
        row, events = recover_partial(self.crawler, self.product, self.row, None, client=self.client)
        self.assertEqual(row['detailed_review_content'], self.row['detailed_review_content'])
        self.assertEqual(row['_lab_failed_urls'], self.row['_lab_failed_urls'])
        self.assertEqual(events[0]['status'], 'summary_mismatch')

    @patch('walmart.tv.lab_partial_recovery.parse_review_page')
    def test_page_without_declared_total_does_not_append_bodies(self, parse):
        parse.return_value = {'reviews': ['unverified'], 'total_review_count': None}
        row, events = recover_partial(self.crawler, self.product, self.row, None, client=self.client)
        self.assertEqual(row['detailed_review_content'], self.row['detailed_review_content'])
        self.assertEqual(row['_lab_failed_urls'], self.row['_lab_failed_urls'])
        self.assertEqual(events[0]['status'], 'summary_mismatch')

    @patch('walmart.tv.lab_partial_recovery.parse_review_page')
    def test_empty_or_duplicate_review_response_remains_pending(self, parse):
        for reviews in ([], ['confirmed']):
            with self.subTest(reviews=reviews):
                parse.return_value = {'reviews': reviews, 'total_review_count': '2',
                                      'count_of_star_ratings': '20', 'star_rating': '4.4'}
                row, events = recover_partial(self.crawler, self.product, self.row, None, client=self.client)
                self.assertEqual(row['_lab_failed_urls'], self.row['_lab_failed_urls'])
                self.assertIn('_review_mismatch', row)
                self.assertEqual(events[0]['status'], 'unverified')

    @patch('walmart.tv.lab_partial_recovery.parse_review_page')
    def test_partial_recovery_keeps_page_pending_if_review_total_still_short(self, parse):
        source = dict(self.row, _review_mismatch={'expected_review_bodies': 3, 'collected_review_bodies': 1})
        parse.return_value = {'reviews': ['new'], 'total_review_count': '2',
                              'count_of_star_ratings': '20', 'star_rating': '4.4'}
        row, _ = recover_partial(self.crawler, self.product, source, None, client=self.client)
        self.assertEqual(row['_lab_failed_urls'], source['_lab_failed_urls'])
        self.assertIn('_review_mismatch', row)

    def test_verified_first_page_replaces_stale_group_and_saved_row_atomically(self):
        url = self.product['product_url'] + '?classType=VARIANT'
        page1 = 'https://www.walmart.com/reviews/product/123?classType=VARIANT'
        product = {'product_url': url}
        source = dict(self.row, _lab_failed_urls=[page1])
        client = FakeNextDataClient({page1: review_next_data(
            '123', ['correct first', 'correct second'], 2, 42, 4.8, classType='VARIANT')})
        previous = ('123', '$100.00', '2', '4.4', '20', 'review1 - confirmed', None)
        expected = ('2', '4.8', '42', 'review1 - correct first ||| review2 - correct second', None)
        with tempfile.TemporaryDirectory() as tmp:
            integrated = Mock(batch_id='batch_1')
            queue = PartialQueue(Path(tmp) / 'save_recovery' / 'lab_partials', integrated.batch_id)
            queue.add(product, source)
            connection = Mock()
            cursor = connection.cursor.return_value
            cursor.fetchall.return_value = [previous]
            cursor.rowcount = 0   # A concurrent edit after the read defeats the guarded UPDATE.
            with patch('walmart.tv.lab_saved_partial.WalmartTVDetailCrawler', return_value=self.crawler), \
                 patch('walmart.tv.lab_partial_recovery.WalmartLabClient', return_value=client):
                result = recover_saved_partials(integrated, connection, tmp)
                self.assertEqual(result[0]['status'], 'failed')
                connection.rollback.assert_called_once()
                connection.commit.assert_not_called()
                self.assertIsNotNone(queue.read(product))
                cursor.rowcount = 1
                result = recover_saved_partials(integrated, connection, tmp)
            self.assertEqual(result[0]['status'], 'recovered')
            self.assertEqual(client.urls, [page1])  # reuses the verified snapshot on resume
            sql, values = cursor.execute.call_args.args
            self.assertIn('count_of_star_ratings IS NOT DISTINCT FROM %s', sql)
            self.assertEqual(values, (*expected, 'Walmart', integrated.batch_id, url, *previous))
            connection.commit.assert_called_once()
            self.assertIsNone(queue.read(product))

    def test_legacy_count_mismatch_without_url_retries_first_page(self):
        page1 = 'https://www.walmart.com/reviews/product/123'
        source = dict(self.row, _lab_failed_urls=[])
        client = FakeNextDataClient({page1: review_next_data('123', [], 0, 0, 0)})
        row, events = recover_partial(self.crawler, self.product, source, None, client=client)
        self.assertEqual(client.urls, [page1])
        self.assertEqual(events[0]['status'], 'group_recovered')
        self.assertIsNone(row['detailed_review_content'])
        self.assertEqual(row['count_of_reviews'], '0')
        self.assertNotIn('_review_mismatch', row)
        with tempfile.TemporaryDirectory() as tmp:
            queue = PartialQueue(tmp, 'batch_1')
            queue.add(self.product, source)
            queue.progress(self.product, row, events)
            self.assertEqual(queue.read(self.product), row)

    def test_incomplete_rebuilt_group_keeps_previous_row_and_retries(self):
        page1 = 'https://www.walmart.com/reviews/product/123'
        source = dict(self.row, _lab_failed_urls=[page1])
        client = FakeNextDataClient({page1: review_next_data(
            '123', [str(i) for i in range(10)], 17, 20, 4.2)})
        row, events = recover_partial(self.crawler, self.product, source, None, client=client)
        self.assertIn(page1 + '?page=2', client.urls)
        self.assertEqual(row, source)
        self.assertEqual(events[0]['status'], 'unresolved')

    def test_wrong_option_first_page_preserves_entire_group_for_retry(self):
        page1 = 'https://www.walmart.com/reviews/product/123?classType=VARIANT'
        product = {'product_url': self.product['product_url'] + '?classType=VARIANT'}
        source = dict(self.row, _lab_failed_urls=[page1])
        client = FakeNextDataClient({page1: review_next_data(
            '123', ['wrong'], 1, 1, 5, classType='REGULAR')})
        row, events = recover_partial(self.crawler, product, source, None, client=client)
        self.assertEqual(row, source)
        self.assertEqual(events[0]['status'], 'unresolved')

    def test_unfailed_blank_similar_is_not_retried(self):
        row = dict(self.row, _lab_failed_urls=[], _lab_similar_deferred=False)
        row.pop('_review_mismatch')
        recover_partial(self.crawler, self.product, row, None, client=self.client)
        self.client.fetch_similar_product_names.assert_not_called()

    def test_partial_snapshot_preserves_first_values_and_archives_after_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = PartialQueue(tmp, 'batch_1')
            path = queue.add(self.product, self.row)
            self.assertEqual(queue.read(self.product), self.row)
            changed = dict(self.row, final_sku_price='$50.00')
            with self.assertRaisesRegex(ValueError, 'differs'):
                queue.add(self.product, changed)
            self.assertEqual(queue.read(self.product), self.row)
            recovered = dict(self.row, detailed_review_content='review1 - confirmed ||| review2 - recovered')
            queue.progress(self.product, recovered, [{'status': 'recovered'}])
            self.assertEqual(queue.read(self.product), recovered)
            with self.assertRaisesRegex(ValueError, 'confirmed field changed'):
                queue.progress(self.product, dict(recovered, final_sku_price='$50.00'), [])
            queue.complete(self.product)
            self.assertFalse(path.exists())
            self.assertEqual(len(list(Path(tmp).rglob('*.saved.json'))), 2)

    def test_invalid_snapshot_does_not_hide_other_pending_products(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = PartialQueue(tmp, 'batch_1')
            (queue.directory / 'bad.pending.json').write_text('{broken', encoding='utf-8')
            queue.add(self.product, self.row)
            entries = list(queue.entries())
            self.assertEqual(sum(product is None for product, _ in entries), 1)
            self.assertEqual(sum(product == self.product for product, _ in entries), 1)
            self.assertTrue((queue.directory / 'bad.pending.json').exists())


if __name__ == '__main__':
    unittest.main()
