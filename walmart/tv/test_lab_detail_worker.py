import unittest
from unittest.mock import Mock

from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler


class LabDetailWorkerTests(unittest.TestCase):
    def test_actual_worker_uses_separate_primary_and_backup_clients(self):
        crawler = WalmartTVDetailCrawler.__new__(WalmartTVDetailCrawler)
        crawler._lab_transport = Mock()
        phases = []

        def collect(product, **kwargs):
            client = kwargs['next_data_client']
            phases.append(client.phase)
            if client.phase == 'primary':
                client.failed_urls.add('https://www.walmart.com/reviews/product/123?page=1')
            return {'item': '123'}

        crawler.crawl_detail_next_data = collect
        first = crawler._crawl_detail_next_data_worker(1, {'product_url': 'https://www.walmart.com/ip/123'}, {})
        recovered = crawler._crawl_detail_next_data_worker(1, {'product_url': 'https://www.walmart.com/ip/123'}, {}, True)
        self.assertEqual(phases, ['primary', 'backup'])
        self.assertEqual(first[1]['_lab_failed_urls'], ['https://www.walmart.com/reviews/product/123?page=1'])
        self.assertEqual(recovered[1]['_lab_failed_urls'], [])

    def test_staged_detail_reuses_confirmed_values_with_resolved_ranks(self):
        crawler = WalmartTVDetailCrawler.__new__(WalmartTVDetailCrawler)
        crawler._lab_transport = Mock()
        url = 'https://www.walmart.com/ip/123'
        crawler._lab_staged_details = {url: {'status': 'ok', 'row': {
            'item': '123', 'product_url': url, 'main_rank': None,
            'final_sku_price': '$100.00', '_detail_source': 'scrapling'}}}
        crawler.crawl_detail_next_data = Mock(side_effect=AssertionError('staged value was refetched'))
        result = crawler._crawl_detail_next_data_worker(1, {'product_url': url, 'main_rank': 7}, {})
        self.assertEqual(result[1]['main_rank'], 7)
        self.assertEqual(result[1]['final_sku_price'], '$100.00')
        crawler.crawl_detail_next_data.assert_not_called()


if __name__ == '__main__':
    unittest.main()
