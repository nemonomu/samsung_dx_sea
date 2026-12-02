"""Similar items via the page's own ItemByIdBtf call, 5s spacing, and review page-1 reuse."""
import json
import unittest
from unittest.mock import Mock, patch

from walmart.tv import lab_transport
from walmart.tv.lab_chain import ChainedTransport
from walmart.tv.lab_next_data import WalmartLabClient
from walmart.tv.lab_transport import LabTransport
from walmart.tv.test_wmart_tv_review_scope import (
    ITEM, SCOPED_PRODUCT_URL, FakeNextDataClient, bare_crawler, review_next_data,
)
from walmart.tv.wmart_tv_next_data import build_btf_request, build_review_url, parse_btf_similar

URL = 'https://www.walmart.com/ip/x/123?classType=REGULAR'
SELLER = 'E51034221C3D42D7A296ACB2C881BCCC'


def detail_data(with_p13n=True, seller=SELLER):
    layout = {'pageMetadata': {'p13nMetadata': 'meta', 'lazyModules': [{'moduleId': 'a'}]}} if with_p13n else {}
    return {'runtimeConfig': {'appVersion': 'usweb-9.9'}, 'props': {'pageProps': {'initialData': {'data': {
        'contentLayout': layout, 'product': {'usItemId': '123', 'sellerId': seller} if seller else {'usItemId': '123'},
    }}}}}


def carousel(title, items):
    return {'type': 'ItemCarousel', 'configs': {'title': title, 'products': [
        {'usItemId': str(i), 'name': f'TV number {i} long name'} for i in items]}}


def payload(*modules, errors=None):
    out = {'data': {'contentLayout': {'modules': list(modules)}}}
    if errors:
        out['errors'] = errors
    return out


class ParseTests(unittest.TestCase):
    def test_exact_module_is_used_and_current_item_is_excluded(self):
        names, state = parse_btf_similar(payload(carousel('Similar items you might like', [123, 5, 6]),
                                                 carousel('See Similar Items', [9])), '123')
        self.assertEqual(state, 'ok')
        self.assertEqual(names, 'TV number 5 long name ||| TV number 6 long name')

    def test_other_carousels_without_similar_means_not_provided(self):
        self.assertEqual(parse_btf_similar(payload(carousel('Top deals for you', [7])), '123'), (None, 'not_provided'))

    def test_errors_or_empty_modules_are_invalid_not_empty(self):
        self.assertEqual(parse_btf_similar(payload(carousel('Top deals for you', [7]), errors=[{'m': 1}]), '123')[1], 'invalid')
        self.assertEqual(parse_btf_similar({'data': {'contentLayout': {'modules': []}}}, '123')[1], 'invalid')
        self.assertEqual(parse_btf_similar(payload(carousel('Similar items you might like', [])), '123')[1], 'invalid')
        self.assertEqual(parse_btf_similar(None, '123')[1], 'invalid')


class BuildTests(unittest.TestCase):
    def test_body_comes_from_detail_html_only(self):
        request, reason = build_btf_request('123', detail_data(), URL, 'h'*64)
        api, headers, body = request
        self.assertIsNone(reason)
        self.assertTrue(api.endswith('/ItemByIdBtf/' + 'h' * 64 + '/ip/123'))
        cls = body['variables']['p13nCls']
        self.assertEqual((cls['p13nMetadata'], cls['pageId'], cls['winnerDetails']['sellerId']), ('meta', '123', SELLER))
        self.assertEqual(headers['WM_PAGE_URL'], URL)
        self.assertEqual(headers['x-o-platform-version'], 'usweb-9.9')
        self.assertNotIn('cookie', {k.lower() for k in headers})

    def test_missing_inputs_are_reported(self):
        no_version = detail_data(); no_version['runtimeConfig'] = {}
        self.assertEqual(build_btf_request('123', no_version, URL, 'h'*64)[1], 'platform_version_missing')
        self.assertEqual(build_btf_request('123', detail_data(with_p13n=False), URL, 'h'*64)[1], 'p13n_inputs_missing')
        self.assertEqual(build_btf_request('123', detail_data(seller=None), URL, 'h'*64)[1], 'seller_missing')


class TransportTests(unittest.TestCase):
    def setUp(self):
        lab_transport._block_seen = False
        self.addCleanup(setattr, lab_transport, '_block_seen', False)
        self.t = LabTransport.__new__(LabTransport)
        self.t.route = 'scrapling'
        self.t._pace = Mock()
        self.t._event = Mock()
        patcher = patch('walmart.tv.lab_transport.btf_hash.resolve', return_value=('a' * 64, 'cache'))
        self.resolve = patcher.start()
        self.addCleanup(patcher.stop)

    def run_post(self, status, body, retry_after=None, zip_ok=True):
        self.t._post = Mock(return_value=(status, body, retry_after))
        return self.t.capture_similar_btf(URL, '123', detail_data(), expected_zip='95829',
                                         location_zip='95829' if zip_ok else '10001')

    def test_spacing_is_five_seconds(self):
        self.assertEqual(lab_transport.REQUEST_SPACING, 5.0)
        self.assertEqual(lab_transport.current_spacing(), 5.0)

    def test_success_not_provided_and_paced_once(self):
        ok = self.run_post(200, json.dumps(payload(carousel('Similar items you might like', [5]))))
        self.assertEqual((ok['status'], ok['names']), ('ok', 'TV number 5 long name'))
        self.t._pace.assert_called_once()
        none = self.run_post(200, json.dumps(payload(carousel('Top deals for you', [7]))))
        self.assertEqual(none['status'], 'not_provided')

    def test_failures_stay_unverified_so_the_browser_path_can_run(self):
        for status, body, reason in ((500, '{}', 'btf_http_500'), (200, 'not json', 'btf_not_json'),
                                     (200, json.dumps(payload(errors=[{'m': 1}])), 'btf_response_invalid')):
            result = self.run_post(status, body)
            self.assertEqual((result['status'], result['meta']['reason']), ('unverified', reason))

    def test_stale_hash_is_looked_up_once_more_then_succeeds(self):
        self.resolve.side_effect = [('a' * 64, 'cache'), ('b' * 64, 'discovered')]
        good = json.dumps(payload(carousel('Similar items you might like', [5])))
        self.t._post = Mock(side_effect=[(412, '{}', None), (200, good, None)])
        result = self.t.capture_similar_btf(URL, '123', detail_data(), html='<html>')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(self.t._post.call_count, 2)
        self.assertTrue(self.t._post.call_args_list[1].args[0].count('b' * 64))
        self.assertEqual(self.resolve.call_args_list[1].kwargs['refresh'], True)

    def test_rate_limit_or_forced_hash_never_triggers_a_rescan(self):
        self.t._post = Mock(return_value=(429, '{}', None))
        with patch.object(LabTransport, '_clock'):
            self.t.capture_similar_btf(URL, '123', detail_data(), html='<html>')
        self.assertEqual(self.resolve.call_count, 1)
        self.resolve.return_value = ('c' * 64, 'env')
        self.t._post = Mock(return_value=(412, '{}', None))
        self.t.capture_similar_btf(URL, '123', detail_data(), html='<html>')
        self.assertEqual(self.t._post.call_count, 1)

    def test_location_mismatch_sends_nothing(self):
        result = self.run_post(200, '{}', zip_ok=False)
        self.assertEqual(result['meta']['reason'], 'location_mismatch_or_unverified')
        self.t._post.assert_not_called()

    def test_429_honors_retry_after_and_slows_the_rest_of_the_run(self):
        with patch.object(LabTransport, '_clock') as clock:
            result = self.run_post(429, '{}', retry_after='30')
        self.assertEqual(result['meta']['reason'], 'btf_http_429')
        self.assertEqual(lab_transport.current_spacing(), 10.1)
        self.assertGreater(clock.call_args.kwargs['not_before'], 0)


class RoutingTests(unittest.TestCase):
    def client(self, source, btf):
        transport = Mock()
        transport.capture_similar_btf.return_value = btf
        transport.capture_similar.return_value = {'names': 'browser names', 'status': 'ok', 'meta': {}}
        client = WalmartLabClient.__new__(WalmartLabClient)
        client.transport, client.phase, client.expected_zip = transport, 'primary', '95829'
        client.similar_deferred, client.failed_urls, client.primary_attempts = False, set(), {}
        client.last_result = {'next_data': detail_data(), 'source': source, 'meta': {'location_zip': '95829'}}
        return client, transport

    def test_http_detail_uses_btf_and_never_opens_the_browser(self):
        client, transport = self.client('scrapling', {'names': 'a', 'status': 'ok', 'meta': {'route': 'scrapling', 'similar_count': 1}})
        result = client.fetch_similar_product_names(URL, current_item='123')
        self.assertEqual(result['names'], 'a')
        self.assertFalse(client.similar_deferred)
        transport.capture_similar.assert_not_called()

    def test_not_provided_is_not_deferred(self):
        client, transport = self.client('curl_cffi_chrome', {'names': None, 'status': 'not_provided', 'meta': {'route': 'curl_cffi_chrome'}})
        result = client.fetch_similar_product_names(URL, current_item='123')
        self.assertIsNone(result['names'])
        self.assertFalse(client.similar_deferred)
        transport.capture_similar.assert_not_called()

    def test_btf_failure_falls_back_to_browser_capture(self):
        client, transport = self.client('scrapling', {'names': None, 'status': 'unverified', 'meta': {'reason': 'btf_http_500'}})
        result = client.fetch_similar_product_names(URL, current_item='123')
        self.assertEqual(result['names'], 'browser names')
        transport.capture_similar.assert_called_once()

    def test_browser_detail_keeps_its_own_capture(self):
        client, transport = self.client('seleniumbase_chrome', None)
        client.fetch_similar_product_names(URL, current_item='123')
        transport.capture_similar_btf.assert_not_called()

    def test_chain_posts_with_the_route_that_served_the_detail(self):
        chain = ChainedTransport()
        scrapling = Mock()
        scrapling.capture_similar_btf.return_value = {'names': None, 'status': 'ok', 'meta': {}}
        chain.clients['scrapling'] = scrapling
        chain.capture_similar_btf(URL, '123', {}, 'scrapling', expected_zip='95829', location_zip='95829')
        scrapling.capture_similar_btf.assert_called_once()
        self.assertEqual(chain.capture_similar_btf(URL, '123', {}, 'curl_cffi_chrome')['meta']['reason'],
                         'btf_route_unavailable')


class ReviewPageOneVerificationTests(unittest.TestCase):
    def collect(self, total, inline, verified=True, ratings='25', star='4.5'):
        page2 = build_review_url(ITEM, 2, SCOPED_PRODUCT_URL)
        client = FakeNextDataClient({
            page2: review_next_data(ITEM, [f'p2 review {i}' for i in range(10)], 20, 25, 4.5,
                                    conditionGroupCode='2', classType='REGULAR', page='2'),
            build_review_url(ITEM, 1, SCOPED_PRODUCT_URL): review_next_data(
                ITEM, inline, int(total), 25, 4.5, conditionGroupCode='2', classType='REGULAR'),
        })
        out = bare_crawler().collect_reviews_next_data(
            ITEM, total, inline, {'product_url': SCOPED_PRODUCT_URL}, star_rating=star, count_of_star_ratings=ratings,
            next_data_client=client, record_errors=False, error_collector=[], note_collector=[], log=False,
            verified_inline=verified)
        return out, client

    def test_verified_inline_still_checks_the_review_page_and_keeps_all_twenty(self):
        inline = [f'p1 review {i}' for i in range(10)]
        (detailed, _, complete), client = self.collect('20', inline)
        self.assertTrue(complete)
        self.assertEqual(detailed.count(' ||| ') + 1, 20)
        self.assertEqual(client.urls, [build_review_url(ITEM, page, SCOPED_PRODUCT_URL) for page in (1, 2)])
        self.assertTrue(detailed.startswith('review1 - p1 review 0'))

    def test_ten_or_fewer_reviews_need_only_one_review_request(self):
        inline = [f'only {i}' for i in range(7)]
        (detailed, _, complete), client = self.collect('7', inline)
        self.assertTrue(complete)
        self.assertEqual(client.urls, [build_review_url(ITEM, 1, SCOPED_PRODUCT_URL)])
        self.assertEqual(detailed.count(' ||| ') + 1, 7)

    def test_unverified_inline_still_fetches_page_one(self):
        inline = [f'p1 review {i}' for i in range(10)]
        _, client = self.collect('20', inline, verified=False)
        self.assertEqual(client.urls[0], build_review_url(ITEM, 1, SCOPED_PRODUCT_URL))

    def test_short_inline_or_missing_summary_still_fetches_page_one(self):
        _, client = self.collect('20', [f'p1 review {i}' for i in range(4)])
        self.assertEqual(client.urls[0], build_review_url(ITEM, 1, SCOPED_PRODUCT_URL))
        _, client = self.collect('20', [f'p1 review {i}' for i in range(10)], star='')
        self.assertEqual(client.urls[0], build_review_url(ITEM, 1, SCOPED_PRODUCT_URL))


if __name__ == '__main__':
    unittest.main()
