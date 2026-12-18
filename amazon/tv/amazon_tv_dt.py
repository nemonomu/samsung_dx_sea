"""
Amazon TV Detail 페이지 크롤러

================================================================================
실행 모드
================================================================================
- 개별 실행: batch_id=None (하드코딩된 batch_id 사용)
- 통합 크롤러: batch_id를 파라미터로 전달

================================================================================
주요 기능
================================================================================
- product_list 테이블에서 해당 batch_id의 제품 URL 조회
- 각 제품 상세 페이지에서 리뷰, 별점, 스펙 등 추출
- Main/BSR에서 수집한 모든 제품 처리

================================================================================
저장 테이블
================================================================================
- tv_retail_com (상세 정보 + 리뷰)
"""

import sys
import os
import time
import random
import shutil
import subprocess
import traceback
import re
from datetime import datetime
from lxml import html
from DrissionPage.errors import BrowserConnectError, ContextLostError, PageDisconnectedError
from selenium.common.exceptions import WebDriverException

# 공통 환경 설정 (작업 디렉토리, 한글 출력, 경로 설정)
_project_root = os.path.abspath(os.path.dirname(__file__))
while _project_root and not os.path.exists(os.path.join(_project_root, 'common', 'setup.py')):
    _parent = os.path.dirname(_project_root)
    if _parent == _project_root:
        break
    _project_root = _parent
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)
from common.setup import setup_environment
setup_environment(__file__)

from amazon.savings import build_amazon_extracted_data, extract_page_savings
from amazon.tv.continue_shopping import (
    ContinueShoppingBlocked, ContinueShoppingRetry, handle_product_interstitial,
    _failure as record_continue_failure,
)
from amazon.tv.scrapling_backup import recover_detail as scrapling_recover_detail, security_failure
from amazon.tv.amazon_tv_screen_size import (
    choose_screen_size, exact_item_model_number, page_identity_matches,
    page_screen_sizes,
)

from common.amazon_base import AmazonBaseCrawler
from common.tv_rating_evidence import TVRatingEvidence, amazon_observation
from amazon.tv.amazon_login import (
    ensure_amazon_login_dp,
    is_amazon_login_verified_dp,
)
from amazon.tv.amazon_tv_cart_price import (
    CartPriceParseError,
    extract_active_cart_offer_line,
    extract_ewc_cart_line,
    extract_pdp_offer_identity,
    hidden_pdp_price_trigger,
    is_hidden_pdp_price_state,
    normalize_money,
    parse_html,
)


def extract_pdp_body_price(page, asin):
    """Read the rendered main selling price on the exact product page."""
    try:
        prices = page.run_js(r'''
        const asin = arguments[0];
        const readAsin = path => path.match(/\/(?:dp|gp\/product)\/([a-z0-9]{10})(?:\/|$)/i)?.[1].toUpperCase();
        const productIds = [...document.querySelectorAll('input#ASIN[name="ASIN"]')].map(node => node.value);
        const canonical = (document.querySelector('link[rel="canonical"]')?.href || '').split(/[?#]/)[0];
        if (!['www.amazon.com', 'amazon.com'].includes(location.hostname)
            || readAsin(location.pathname) !== asin
            || (productIds.length ? productIds.some(id => id !== asin) : readAsin(canonical) !== asin)) return [];

        return [...document.querySelectorAll(
            '#apex_desktop .apex-core-price-identifier .priceToPay > span[aria-hidden="true"]'
        )].filter(node =>
            !node.closest('#apex_desktop_usedAccordionRow')
            && node.getClientRects().length && getComputedStyle(node).visibility === 'visible'
        ).map(node => node.textContent.trim()).filter(Boolean);
        ''', asin)
    except (BrowserConnectError, ContextLostError, PageDisconnectedError, TimeoutError):
        # A lost browser/context needs the existing product retry/restart path.
        raise
    except Exception as exc:
        if 'timeout' in str(exc).lower() or 'time out' in str(exc).lower():
            raise
        print(f'  [WARNING] PDP body price failed: item={asin}, error={exc}; continuing price fallback')
        return None
    try:
        unique = {normalize_money(price) for price in prices or []}
    except CartPriceParseError:
        return None
    return unique.pop() if len(unique) == 1 else None


# Dedicated trusted profile for Amazon detail collection.
# Seed it once from regular Chrome, then preserve the authenticated
# crawler session so a successful RDP verification is not overwritten.
TRUSTED_PROFILE_DIR = r'C:\chrome_profile_amzn'
CART_URL = 'https://www.amazon.com/gp/cart/view.html'
TRUSTED_PROFILE_SOURCE = os.path.join(
    os.environ.get('LOCALAPPDATA', ''), 'Google', 'Chrome', 'User Data')
# 사본에 필요한 최소 파일 (Cookies가 핵심 — 세션 신원)
_TRUSTED_PROFILE_FILES = [
    ('Local State',),
    ('Default', 'Preferences'),
    ('Default', 'Network', 'Cookies'),
]


def refresh_trusted_profile(source_dir=None, dest_dir=None):
    """Use an existing crawler profile; seed it from Chrome only once.

    Returns:
        bool: existing or newly copied Cookies are available.
    """
    source_dir = source_dir or TRUSTED_PROFILE_SOURCE
    dest_dir = dest_dir or TRUSTED_PROFILE_DIR

    existing_cookies = os.path.join(
        dest_dir, 'Default', 'Network', 'Cookies'
    )
    try:
        if (
            os.path.isfile(existing_cookies)
            and os.path.getsize(existing_cookies) > 0
        ):
            print(f"[INFO] Preserving existing Amazon profile session: {dest_dir}")
            return True
    except OSError:
        pass

    if not os.path.exists(os.path.join(source_dir, 'Local State')):
        print(f"[INFO] 신뢰 프로필 원본 없음({source_dir}) → 리프레시 생략")
        return False

    cookies_ok = False
    for parts in _TRUSTED_PROFILE_FILES:
        src = os.path.join(source_dir, *parts)
        dst = os.path.join(dest_dir, *parts)
        if not os.path.exists(src):
            print(f"[WARNING] 신뢰 프로필 원본 파일 없음: {src}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        is_cookies = parts[-1] == 'Cookies'
        try:
            shutil.copy2(src, dst)
            if is_cookies:
                cookies_ok = True
        except (PermissionError, OSError):
            # Chrome 실행 중 잠금 — VSS 스냅샷 복사로 우회
            try:
                result = subprocess.run(
                    ['esentutl', '/y', src, '/vss', '/d', dst],
                    capture_output=True, timeout=120,
                )
                if result.returncode == 0 and is_cookies:
                    cookies_ok = True
                elif result.returncode != 0:
                    print(f"[WARNING] 신뢰 프로필 VSS 복사 실패({parts[-1]}): rc={result.returncode}")
            except Exception as e:
                print(f"[WARNING] 신뢰 프로필 복사 실패({parts[-1]}): {e}")

    if cookies_ok:
        print(f"[INFO] 신뢰 프로필 리프레시 완료: {source_dir} → {dest_dir}")
    else:
        print("[WARNING] 신뢰 프로필 Cookies 갱신 실패 — 기존 사본으로 진행")
    return cookies_ok

# 리뷰 로그인 게이트("account verification") 대응 정책 — 감지/기록/스킵만 한다.
# 실측 근거(2026-07-04~05):
#   - 브라우저 재시작(쿠키 유지)으로 안 풀림 (7/4 19:07 recovery, 재시작 직후에도 지속)
#   - 쿠키 초기화는 역효과 (신선한 익명 세션이 게이트의 표적 — 삭제 즉시 게이트)
#   - 시간 경과로만 해제 (7/4 22:51, 3.7시간 후 정상)
# → 런 중 재시작·대기는 시간 낭비라 하지 않고, 리뷰만 건너뛰고 나머지 필드를
#   계속 수집한다. 리뷰 백필은 STEP 4(시간차 프로브 + dt_update 모드 4) 담당.


class AmazonTVDetailCrawler(AmazonBaseCrawler):
    # ========================================================================
    # tv_retail_com 컬럼 매핑 (INSERT/UPDATE 공통 단일 소스)
    # ========================================================================
    # crawl_detail이 combined_data에 채우는 추출 필드들 — INSERT/UPDATE 모두 사용.
    # 새 추출 필드 추가 시:
    #   1) crawl_detail에서 combined_data에 키 추가
    #   2) EXTRACTED_FIELDS 리스트에 추가
    # → INSERT(dt)와 UPDATE(dt_update) 모두 자동 반영됨
    EXTRACTED_FIELDS = [
        'item',
        'star_rating',
        'count_of_star_ratings',
        'final_sku_price',
        'original_sku_price',
        'savings',
        'discount_type',
        'sku_popularity',
        'number_of_units_purchased_past_month',
        'model_year',
        'screen_size',
        'summarized_review_content',
        'detailed_review_content',
    ]

    # product_list에서 전달받는 메타 필드 (INSERT만 사용 — UPDATE는 기존 row 그대로 유지)
    PASSTHROUGH_FIELDS = [
        'page_type',
        'retailer_sku_name',
        'product_url',
        'redirect',
        'fastest_delivery',
        'delivery_availability',
        'available_quantity_for_purchase',
        'main_rank',
        'bsr_rank',
        'calendar_week',
    ]

    # DB 저장 시 코드가 직접 채우는 메타 필드
    SAVE_META_FIELDS = {
        'crawl_datetime': 'CURRENT_TIMESTAMP',
        'account_name': 'account_name',
        'batch_id': 'batch_id',
        'country': 'SEA',
    }

    """
    Amazon TV Detail 페이지 크롤러
    """

    # ========================================================================
    # Init
    # ========================================================================
    def __init__(self, batch_id=None, test_mode=False, require_amazon_login=False):
        """초기화. batch_id: 통합 크롤러에서 전달, test_mode: 테스트 모드 여부"""
        super().__init__()
        self.account_name = 'Amazon'
        self.amazon_zip_code = '10001'
        self.product_type = 'TV'
        self.page_type = 'detail'
        self.batch_id = batch_id
        self.test_mode = test_mode
        self._column_ratings = TVRatingEvidence()
        self.require_amazon_login = require_amazon_login
        self.item_mst_table = 'tv_item_mst'  # is_product_excluded 조회 테이블
        self.page = None  # DrissionPage 객체

        # 스크린샷 캡처 설정
        self.capture_enabled = False  # 속도 위해 비활성화 (데이터 무영향, 진단은 save_debug_html)
        self.capture_base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'capture')
        # page_type별 캡처 제한 (main 10개, bsr 10개)
        self.capture_main_count = 0
        self.capture_bsr_count = 0
        self.capture_limit_per_type = 10

        # SPEC DIFF 누적 (run() 끝에 일괄 출력용)
        # 각 entry: {'item': str, 'mst_sku': str|None, 'page_sku': str|None,
        #            'mst_screen_size': str|None, 'screen_size': str|None}
        self.spec_diffs = []
        self.detail_report = {
            'product': 'TV',
            'batch_id': batch_id,
            'main_records': 0,
            'bsr_records': 0,
            'detail_records': 0,
            'saved_records': 0,
            'listing_only_records': 0,
            'listing_fallback_reason': None,
            'login_cookie_snapshot_saved': None,
            'redirects': [],
            'run_errors': [],
            'cart_price_resolutions': [],
            'review_gated_count': 0,     # 리뷰 로그인 게이트 감지 상품 수
            'review_gate_restarts': 0,   # 게이트로 인한 브라우저 재시작 횟수
        }
        self._initialization_failure_reason = None
        self._product_counts_loaded = False
        self._first_detail_html_saved = False
        # 신뢰 프로필 사용 여부 — detail 전용 (dt_update는 __init__에서 False로 해제).
        # 실제 리프레시/적용은 initialize()에서 브라우저 실행 직전에 수행.
        self.use_trusted_profile = True
        # DrissionPage auto_port()는 user-data-dir을 임시 프로필로 덮어쓴다.
        # 고정 전용 포트로 실제 C:\chrome_profile_amzn 세션을 유지한다.
        self.browser_debug_port = os.environ.get(
            'AMAZON_TV_CHROME_DEBUG_PORT', '9223'
        )
        self.browser_profile_directory = 'Default'
        # Never click Add twice for the same ASIN+merchant during one process,
        # including crawl_detail retries after a browser/navigation failure.
        self._cart_add_attempted_offers = set()

    def _record_cart_price_resolution(self, resolution):
        """Record one successful exact-offer cart price without duplicates."""
        records = self.detail_report.setdefault('cart_price_resolutions', [])
        key = (
            resolution.get('item'),
            resolution.get('merchant'),
        )
        for existing in records:
            existing_key = (
                existing.get('item'),
                existing.get('merchant'),
            )
            if existing_key == key:
                if existing == resolution:
                    return False
                existing.clear()
                existing.update(resolution)
                action = 'updated'
                break
        else:
            records.append(dict(resolution))
            action = 'resolved'

        print(
            f'  [CART PRICE REPORT] {action} '
            f"item={resolution.get('item')}, "
            f"price={resolution.get('price')}, "
            f"source={resolution.get('source')}, "
            f"trigger={resolution.get('trigger')}, "
            f"merchant={resolution.get('merchant')}, "
            f"quantity={resolution.get('quantity')}"
        )
        return True

    def _normalize_redirect_name(self, value):
        """Compare redirect names by ignoring only whitespace runs and case."""
        return re.sub(r'\s+', ' ', value or '').strip().casefold()

    def _landing_product_title(self):
        try:
            tree = html.fromstring(self.page.html)
            title = tree.xpath('string(//*[@id="productTitle"])')
            return re.sub(r'\s+', ' ', title or '').strip() or None
        except Exception:
            return None

    def resolve_loaded_product_url_for_tv(self, product, product_url, previous_url=None):
        """Keep the listing identity when the loaded page has another ASIN."""
        current_url = self.page.url

        if previous_url and current_url == previous_url:
            print("[WARNING] Page load failed: URL unchanged")
            raise Exception("Page load failed - URL unchanged")

        if 'amazon.com' not in current_url:
            print("[WARNING] Page load failed: not amazon.com")
            raise Exception("Page load failed - not amazon.com")

        original_item = self.extract_item(product_url)
        current_item = self.extract_item(current_url)
        product['redirect'] = False

        if original_item:
            product['item'] = original_item

        if original_item and current_item and original_item != current_item:
            listing_name = product.get('retailer_sku_name') or ''
            landing_name = self._landing_product_title()
            same_name_redirect = bool(
                listing_name
                and landing_name
                and self._normalize_redirect_name(listing_name) == self._normalize_redirect_name(landing_name)
            )
            product.update({
                'redirect': True,
                'landing_url': current_url,
                'landing_asin': current_item,
                '_original_asin': original_item,
                '_listing_retailer_sku_name': listing_name or None,
                '_landing_retailer_sku_name': landing_name,
            })

            # Matching titles do not establish identity across different ASINs.
            # Keep the original item and product_url together, and do not
            # collect details from the landing page under either identity.
            product.pop('_redirect_use_landing', None)
            product.update({
                '_detail_skip': 'asin_mismatch',
                '_redirect_decision': ('same_name_listing_only' if same_name_redirect
                                       else 'name_mismatch_listing_only'),
            })
            print(
                "  [WARNING] detail skip: listed ASIN != landing ASIN "
                f"listed={original_item} landing={current_item} landing_url={current_url} "
                f"listing_name={listing_name!r} landing_name={landing_name!r}"
            )
            self.detail_report['redirects'].append({
                'url': product_url,
                'landing_url': current_url,
                'asin': original_item,
                'landing_asin': current_item,
                'decision': product['_redirect_decision'],
                'listing_name': listing_name,
                'landing_name': landing_name,
            })
            return current_url, False

        return current_url, False

    def _item_url_consistent(self, product):
        """A present item must match the ASIN in its product URL."""
        item = product.get('item')
        if not item:
            return True
        url_asin = self.extract_item(product.get('product_url'))
        return bool(isinstance(url_asin, str) and url_asin
                    and str(item).strip().upper() == url_asin.upper())

    # ========================================================================
    # Run
    # ========================================================================
    def _set_loaded_product_counts(self, product_list):
        '''Populate report counts for the product_list rows handled by this run.'''
        self.detail_report['main_records'] = sum(
            1 for product in product_list if product.get('page_type') == 'main'
        )
        self.detail_report['bsr_records'] = sum(
            1 for product in product_list
            if product.get('bsr_rank') not in (None, '', 0, '0')
        )
        self._product_counts_loaded = True

    def save_listing_only_fallback(self, reason):
        '''Insert still-unsaved listing rows when Detail cannot be collected.

        This deliberately does not crawl a PDP or upsert tv_item_mst. Existing
        rows for the same account/batch/product_url are excluded by
        load_product_list(), so a partial Detail run only fills its missing
        retail rows.
        '''
        reason = str(reason or 'detail_unavailable')
        self.detail_report['batch_id'] = self.batch_id
        self.detail_report['listing_fallback_reason'] = reason
        self.detail_report['run_errors'].append({
            'stage': 'detail_listing_fallback',
            'message': reason,
            'url': None,
        })
        print(
            f'[WARNING] Detail unavailable ({reason}) - '
            'saving unsaved listing rows only'
        )

        try:
            # Clear any failed initialization transaction before the DB-only
            # product-list query (for example, an XPath SQL load failure).
            self.safe_rollback()
            product_list = self.load_product_list()
            if not self._product_counts_loaded:
                self._set_loaded_product_counts(product_list)
            if not product_list:
                print('[WARNING] Listing-only fallback: no rows available to save')
                return 0

            saved = 0
            for index, product in enumerate(product_list, 1):
                # No PDP was opened, so redirect state is unknown rather than False.
                product['redirect'] = None
                product['savings'] = None  # No PDP badge was collected.
                if self.save_to_retail_com(product):
                    saved += 1
                else:
                    failed_url = product.get('product_url') or '-'
                    print(
                        f'[ERROR] Listing-only fallback save failed '
                        f'({index}/{len(product_list)}): '
                        f'{failed_url}'
                    )

            self.detail_report['saved_records'] += saved
            self.detail_report['listing_only_records'] += saved
            table_name = 'test_tv_retail_com' if self.test_mode else 'tv_retail_com'
            print(
                f'[FALLBACK DONE] Listing rows: {len(product_list)}, '
                f'Saved: {saved}, Table: {table_name}, batch_id: {self.batch_id}'
            )
            return saved
        except Exception as exc:
            print(f'[ERROR] Listing-only fallback failed: {exc}')
            traceback.print_exc()
            return 0

    def run(self):
        """실행: initialize() → load_product_list() → 제품별 crawl_detail() → save_to_retail_com() → 리소스 정리"""
        try:
            if not self.initialize():
                self.save_listing_only_fallback(
                    self._initialization_failure_reason or 'initialization_failed'
                )
                print("[ERROR] Initialization failed")
                return False

            product_list = self.load_product_list()
            if not product_list:
                print("[ERROR] No products found")
                return False
            self._set_loaded_product_counts(product_list)

            total_saved = 0

            for i, product in enumerate(product_list, 1):
                try:
                    retailer_sku_name = product.get('retailer_sku_name') or 'N/A'
                    product_url = product.get('product_url')
                    print(f"\n[{i}/{len(product_list)}] {retailer_sku_name}")

                    combined_data = self.crawl_detail(product)
                    if combined_data:
                        detail_loaded = combined_data is not product
                        if detail_loaded:
                            self.detail_report['detail_records'] += 1
                        elif not combined_data.get('_detail_skip'):
                            # crawl_detail returned only the original listing row;
                            # no landing page state was verified.
                            combined_data['redirect'] = None
                        if combined_data.get('_detail_skip') == 'asin_mismatch':
                            print("[INFO] 리다이렉트 감지 - product_list 기본 정보만 저장")
                            if self.save_to_retail_com(combined_data):
                                total_saved += 1
                                self.detail_report['saved_records'] += 1
                        else:
                            if detail_loaded:
                                self.upsert_item_mst(combined_data)
                            if self.save_to_retail_com(combined_data):
                                total_saved += 1
                                self.detail_report['saved_records'] += 1
                                if not detail_loaded:
                                    self.detail_report['listing_only_records'] += 1

                    time.sleep(random.uniform(2, 4))

                except Exception as e:
                    error_msg = str(e).lower()
                    print(f"[ERROR] Product {i} failed: {e}")
                    self.detail_report['run_errors'].append({
                        'stage': 'detail',
                        'message': str(e),
                        'url': product_url,
                    })

                    if "dom timeout" in error_msg:
                        print(f"[INFO] DOM 타임아웃 - 브라우저 재시작 후 현재 상품 스킵")
                        product['redirect'] = None
                        if self.save_to_retail_com(product):
                            total_saved += 1
                            self.detail_report['saved_records'] += 1
                            self.detail_report['listing_only_records'] += 1
                        self.restart_browser()
                        continue

                    if "redirect detected" in error_msg:
                        print("[INFO] 리다이렉트 감지 - product_list 기본 정보만 저장")
                        self.ensure_listing_item(product)
                        product['redirect'] = None
                        if self.save_to_retail_com(product):
                            total_saved += 1
                            self.detail_report['saved_records'] += 1
                            self.detail_report['listing_only_records'] += 1
                        continue

                    if isinstance(e, ContinueShoppingBlocked) or "amazon recovery unresolved" in error_msg:
                        print("[INFO] Amazon 페이지 복구 실패 - product_list 기본 정보만 저장")
                        product['redirect'] = None
                        if self.save_to_retail_com(product):
                            total_saved += 1
                            self.detail_report['saved_records'] += 1
                            self.detail_report['listing_only_records'] += 1
                        continue

                    retry_success = False
                    backup_forbidden = security_failure(e)
                    for retry_attempt in range(1, 3):
                        print(f"[INFO] 브라우저 재시작 후 해당 상품 재시도 ({retry_attempt}/2)")
                        if not self.restart_browser():
                            continue

                        try:
                            combined_data = self.crawl_detail(product)
                            if not combined_data or (combined_data is product and not combined_data.get('_detail_skip')):
                                print('[WARNING] 재시도에서 상세 결과를 얻지 못함')
                                continue
                            if combined_data:
                                detail_loaded = combined_data is not product
                                if detail_loaded:
                                    self.detail_report['detail_records'] += 1
                                elif not combined_data.get('_detail_skip'):
                                    combined_data['redirect'] = None
                                if combined_data.get('_detail_skip') == 'asin_mismatch':
                                    print("[INFO] 리다이렉트 감지 - product_list 기본 정보만 저장")
                                    if self.save_to_retail_com(combined_data):
                                        total_saved += 1
                                        self.detail_report['saved_records'] += 1
                                else:
                                    if detail_loaded:
                                        self.upsert_item_mst(combined_data)
                                    if self.save_to_retail_com(combined_data):
                                        total_saved += 1
                                        self.detail_report['saved_records'] += 1
                                        if not detail_loaded:
                                            self.detail_report['listing_only_records'] += 1
                            if combined_data.get('_detail_skip'):
                                print('[INFO] 재시도 후 목록 정보만 저장')
                            else:
                                print('[SUCCESS] 재시도 상세 수집 완료')
                            retry_success = True
                            break
                        except Exception as retry_e:
                            print(f"[ERROR] 재시도 실패 ({retry_attempt}/2): {retry_e}")
                            if isinstance(retry_e, ContinueShoppingBlocked) or security_failure(retry_e):
                                backup_forbidden = True
                                break

                    if retry_success:
                        continue

                    if not backup_forbidden:
                        backup_data, backup_status = scrapling_recover_detail(self, product)
                        print(f'[SCRAPLING BACKUP] item={self.extract_item(product_url)} status={backup_status}')
                        if backup_data:
                            if self.save_to_retail_com(backup_data):
                                total_saved += 1
                                self.detail_report['saved_records'] += 1
                                self.detail_report['scrapling_partial_records'] = self.detail_report.get('scrapling_partial_records', 0) + 1
                            else:
                                self.detail_report['run_errors'].append({
                                    'stage': 'scrapling_backup_save', 'message': 'save failed or unconfirmed',
                                    'url': product_url,
                                })
                            continue

                    # 모든 에러 발생 시 product_list 기본 정보는 저장
                    product['redirect'] = None
                    if self.save_to_retail_com(product):
                        total_saved += 1
                        self.detail_report['saved_records'] += 1
                        self.detail_report['listing_only_records'] += 1
                    continue

            table_name = 'test_tv_retail_com' if self.test_mode else 'tv_retail_com'
            print(f"[DONE] Processed: {len(product_list)}, Saved: {total_saved}, Table: {table_name}, batch_id: {self.batch_id}")

            self.print_spec_diff_summary()

            return True

        except Exception as e:
            self.save_listing_only_fallback(
                f'crawler_failed:{type(e).__name__}: {e}'
            )
            print(f"[ERROR] Crawler failed: {e}")
            traceback.print_exc()
            return False

        finally:
            self._column_ratings.publish(self.account_name, self.batch_id)
            if self.page:
                try:
                    self.page.quit()
                except Exception as cleanup_error:
                    print(f'[WARNING] Detail browser cleanup failed: {cleanup_error}')
            if self.db_conn:
                try:
                    self.db_conn.close()
                except Exception as cleanup_error:
                    print(f'[WARNING] Detail DB cleanup failed: {cleanup_error}')

    # ========================================================================
    # Run Preparation
    # ========================================================================
    def initialize(self):
        """초기화: batch_id 설정 → DB 연결 → XPath 로드 → DrissionPage 설정 → 로그 정리"""
        # 1. batch_id 설정
        if not self.batch_id:
            self.batch_id = 't_a_20260518_084638'

        self._initialization_failure_reason = None
        self.detail_report['batch_id'] = self.batch_id

        # 2. DB 연결
        if not self.connect_db():
            self._initialization_failure_reason = 'db_connection_failed'
            return False

        # 3. XPath 로드
        if not self.load_xpaths(self.account_name, self.page_type, 'SEA', 'TV'):
            self._initialization_failure_reason = 'xpath_load_failed'
            return False

        # 3.5. 신뢰 프로필 리프레시 + 적용 (detail 전용) — 사본 유효기간이 ~2일이라
        # 매 런 원본에서 새로 발급. 리프레시 실패 시 기존 사본, 그것도 없으면 기본 프로필.
        if getattr(self, 'use_trusted_profile', False):
            refresh_trusted_profile()
            cookies_path = os.path.join(TRUSTED_PROFILE_DIR, 'Default', 'Network', 'Cookies')
            if os.path.exists(cookies_path):
                self.browser_user_data_dir = TRUSTED_PROFILE_DIR
            else:
                print(f"[INFO] 신뢰 프로필 사본 없음({TRUSTED_PROFILE_DIR}) → 기본 프로필 사용")

        # 4. 브라우저 설정 (DrissionPage)
        self._initialization_failure_reason = 'browser_setup_failed'
        # 로그인 필수 실행은 쿠키 복원/로그인을 첫 Amazon navigation으로
        # 수행하고, 인증 성공 뒤 ZIP을 한 번만 설정한다.
        self.skip_initial_zip = bool(self.require_amazon_login)
        try:
            if not self.setup_browser():
                self._initialization_failure_reason = 'browser_setup_failed'
                return False
        except Exception as e:
            print(f"[ERROR] Initialize failed: Amazon browser setup failed - {e}")
            traceback.print_exc()
            return False
        finally:
            self.skip_initial_zip = False

        # 같은 Detail 브라우저 세션에서 로그인한 뒤 PDP URL만 연다.
        # 로그인 뒤 review page 직접 접근이나 review-link 클릭은 하지 않는다.
        if self.require_amazon_login:
            self._initialization_failure_reason = 'amazon_login_initialization_failed'
            try:
                login_timeout = int(os.environ.get('AMAZON_LOGIN_TIMEOUT', '180'))
                if not ensure_amazon_login_dp(self.page, timeout_seconds=login_timeout):
                    self._initialization_failure_reason = 'amazon_login_failed'
                    print("[ERROR] Amazon 로그인 실패 — Detail 크롤링을 시작하지 않습니다.")
                    return False
                # 계정 로그인으로 배송지가 바뀔 수 있으므로 운영 ZIP을 다시 적용한다.
                snapshot_saved = bool(
                    getattr(self.page, 'amazon_cookie_snapshot_saved', False)
                )
                self.detail_report['login_cookie_snapshot_saved'] = snapshot_saved
                if not snapshot_saved:
                    print(
                        '[WARNING] Amazon login succeeded, but the cookie '
                        'snapshot was not saved. OTP may recur next run.'
                    )
                if not self.set_amazon_zip_code(self.amazon_zip_code):
                    self._initialization_failure_reason = 'post_login_zip_failed'
                    print("[ERROR] 로그인 후 Amazon ZIP code 재설정 실패")
                    return False
            except Exception as e:
                print(f"[ERROR] Amazon 로그인 초기화 실패: {e}")
                return False

        # 5. 로그 정리
        self.cleanup_old_logs()
        self._initialization_failure_reason = None

        print(f"[INFO] batch_id: {self.batch_id}")
        return True

    def load_product_list(self):
        """amazon_tv_product_list 테이블에서 제품 URL 및 기본 정보 조회.

        같은 batch로 이미 tv_retail_com에 저장된 product_url은 제외한다(skip-existing).
        - 신규 런: 해당 batch 저장 행이 없어 no-op → 전체 로드
        - 재개(--resume-from detail 같은 batch_id): 이미 저장된 제품은 건너뛰고 누락분만
          처리 → 중복 INSERT 없이 중단 지점부터 이어받기.
        """
        if not self.ensure_db_connection():
            print("[ERROR] load_product_list: no DB connection")
            return []
        try:
            cursor = self.db_conn.cursor()

            retail_table = 'test_tv_retail_com' if self.test_mode else 'tv_retail_com'
            query = f"""
                SELECT
                    pl.retailer_sku_name,
                    pl.fastest_delivery,
                    pl.delivery_availability, pl.number_of_units_purchased_past_month,
                    pl.available_quantity_for_purchase, pl.discount_type,
                    pl.main_rank, pl.bsr_rank, pl.product_url, pl.calendar_week,
                    pl.crawl_datetime, pl.page_type
                FROM amazon_tv_product_list pl
                WHERE pl.account_name = %s AND pl.batch_id = %s AND pl.product_url IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM {retail_table} rc
                      WHERE rc.account_name = pl.account_name
                        AND rc.batch_id = pl.batch_id
                        AND rc.product_url = pl.product_url
                  )
                ORDER BY pl.id
            """

            cursor.execute(query, (self.account_name, self.batch_id))
            rows = cursor.fetchall()
            cursor.close()

            product_list = []
            for row in rows:
                product = {
                    'account_name': self.account_name,
                    'retailer_sku_name': row[0],
                    'fastest_delivery': row[1],
                    'delivery_availability': row[2],
                    'number_of_units_purchased_past_month': row[3],
                    'available_quantity_for_purchase': row[4],
                    'discount_type': row[5],
                    'main_rank': row[6],
                    'bsr_rank': row[7],
                    'product_url': row[8],
                    'calendar_week': row[9],
                    'crawl_datetime': row[10],
                    'page_type': row[11],
                }
                product_list.append(product)

            print(f"[INFO] Loaded {len(product_list)} products to crawl (already-saved in this batch excluded)")
            return product_list

        except Exception as e:
            print(f"[ERROR] Failed to load product list: {e}")
            traceback.print_exc()
            return []

    def normalize_available_quantity_for_purchase(self, raw_value):
        """Preserve Amazon availability text when it has no numeric quantity."""
        if not raw_value:
            return None

        text = str(raw_value).strip()
        if not text:
            return None

        quantity = self.convert_first_number(text)
        if quantity:
            return quantity

        if text.lower() == 'in stock':
            return 'In Stock'

        return None

    # ========================================================================
    # Detail Crawl
    # ========================================================================
    @staticmethod
    def _is_visibly_rendered(element):
        return bool(element.states.is_displayed and element.states.has_rect)

    def _visible_cart_add_button(self):
        buttons = self.page.eles(
            'css:input#add-to-cart-button[name="submit.add-to-cart"]'
        ) or []
        visible = [
            button for button in buttons
            if self._is_visibly_rendered(button)
        ]
        if len(visible) != 1:
            raise RuntimeError(
                'expected one visible Add-to-Cart button, '
                f'found {len(visible)}'
            )
        return visible[0]

    def _visible_warranty_decline_button(self, asin):
        panes = self.page.eles('css:#attach-warranty-pane', timeout=0.2) or []
        visible_panes = [
            pane for pane in panes if self._is_visibly_rendered(pane)
        ]
        if not visible_panes:
            return None
        if len(visible_panes) != 1:
            raise RuntimeError(
                f'expected one visible warranty pane, found {len(visible_panes)}'
            )

        pane_tree = parse_html(self.page.html)
        pane_asins = {
            str(value or '').strip().upper()
            for value in pane_tree.xpath("//*[@id='attach-baseAsin']/@value")
            if str(value or '').strip()
        }
        if pane_asins != {asin}:
            raise RuntimeError(
                f'warranty pane ASIN mismatch: expected={asin}, '
                f'found={sorted(pane_asins)}'
            )

        buttons = self.page.eles(
            "css:#attach-warranty-pane "
            "#attachSiNoCoverage input.a-button-input[type='submit']",
            timeout=0.2,
        ) or []
        visible_buttons = [
            button for button in buttons
            if self._is_visibly_rendered(button)
        ]
        if len(visible_buttons) != 1:
            raise RuntimeError(
                'expected one visible warranty No-thanks button, '
                f'found {len(visible_buttons)}'
            )
        return visible_buttons[0]

    def _wait_after_cart_add(self, asin, timeout_seconds=15):
        """Decline one exact-ASIN warranty pane; never select a plan."""
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            decline = self._visible_warranty_decline_button(asin)
            if decline:
                print(
                    f'  [CART PRICE] Warranty No-thanks once: item={asin}'
                )
                if not self.click_element(
                    decline, label='Cart price warranty No-thanks'
                ):
                    raise RuntimeError('warranty No-thanks click failed')
                time.sleep(1)
                return 'warranty_declined'

            try:
                if extract_ewc_cart_line(parse_html(self.page.html), asin):
                    return 'ewc_ready'
            except CartPriceParseError:
                pass
            time.sleep(0.5)
        return 'no_interstitial_detected'

    def _load_exact_cart_offer(self, offer):
        self.page.get(CART_URL)
        time.sleep(random.uniform(1.5, 2.5))
        if not self.recover_amazon_pages():
            raise RuntimeError('Amazon cart recovery unresolved')
        if not is_amazon_login_verified_dp(self.page):
            raise RuntimeError('Amazon login was not verified on the cart page')
        return extract_active_cart_offer_line(
            parse_html(self.page.html),
            offer.asin,
            offer.merchant_id,
        )

    def _restore_exact_offer_pdp(self, product_url, offer):
        self.page.get(product_url)
        time.sleep(random.uniform(1.5, 2.5))
        if not self.recover_amazon_pages():
            raise RuntimeError('Amazon PDP recovery unresolved after cart')

        loaded_asin = self.extract_item(self.page.url)
        if loaded_asin != offer.asin:
            raise RuntimeError(
                f'PDP ASIN changed after cart: expected={offer.asin}, '
                f'loaded={loaded_asin}'
            )

        restored_tree = parse_html(
            self.page.run_js('return document.documentElement.outerHTML')
        )
        restored_offer = extract_pdp_offer_identity(
            restored_tree, offer.asin
        )
        if restored_offer is None:
            raise RuntimeError(
                f'PDP offer missing after cart: item={offer.asin}'
            )
        if restored_offer.merchant_id != offer.merchant_id:
            raise RuntimeError(
                'PDP merchant changed after cart: '
                f'expected={offer.merchant_id}, '
                f'loaded={restored_offer.merchant_id}'
            )
        return restored_tree, restored_offer

    def resolve_hidden_price_from_cart(
        self, tree, item, product_url, current_price
    ):
        """Resolve a hidden price from the exact ASIN+merchant cart row.

        Recognized hidden-price states keep the existing behavior: an existing
        matching row is read first, then Add-to-Cart is clicked at most once
        per ASIN+merchant when the row is absent. For an empty price whose PDP
        state is not recognized, only an already-existing exact cart offer is
        read; the item is never added. The PDP is restored before normal
        spec/review collection continues.
        """
        trigger = hidden_pdp_price_trigger(tree, current_price)
        if trigger is None:
            # Preserve explicit non-dollar states such as "Currently
            # unavailable.". The conservative cart fallback applies only
            # when the price extractor returned no value at all.
            if str(current_price or '').strip():
                return current_price, False, None, tree, None

            offer = extract_pdp_offer_identity(tree, item)
            if offer is None:
                return current_price, False, None, tree, None

            restored_tree = tree
            try:
                line = self._load_exact_cart_offer(offer)
            finally:
                restored_tree, _ = self._restore_exact_offer_pdp(
                    product_url, offer
                )

            if line is None:
                print(
                    '  [PRICE ISSUE] '
                    f'item={offer.asin} '
                    'issue_type=exact_cart_offer_not_found '
                    'action=price_null'
                )
                return None, False, None, restored_tree, None

            resolution = {
                'item': offer.asin,
                'price': line.price,
                'source': 'cart_existing_exact_offer',
                'trigger': 'unrecognized_price_state',
                'merchant': offer.merchant_id,
                'quantity': line.quantity,
            }
            return (
                line.price,
                True,
                'cart_existing_exact_offer',
                restored_tree,
                resolution,
            )

        offer = extract_pdp_offer_identity(tree, item)
        if offer is None:
            raise CartPriceParseError(
                f'PDP buy-box offer missing for ASIN {item}'
            )

        resolved_price = current_price
        resolved_source = None
        restored_tree = tree
        try:
            line = self._load_exact_cart_offer(offer)
            if line is not None:
                resolved_price = line.price
                resolved_source = 'cart_existing_exact_offer'
                print(
                    '  [CART PRICE] Existing exact offer: '
                    f'item={offer.asin}, merchant={offer.merchant_id}, '
                    f'quantity={line.quantity}, price={line.price}'
                )
            else:
                restored_tree, restored_offer = self._restore_exact_offer_pdp(
                    product_url, offer
                )
                if not is_hidden_pdp_price_state(
                    restored_tree, current_price
                ):
                    raise RuntimeError(
                        f'hidden-price state changed before Add: item={offer.asin}'
                    )

                add_key = (offer.asin, offer.merchant_id)
                if add_key in self._cart_add_attempted_offers:
                    raise RuntimeError(
                        'Add-to-Cart already attempted for exact offer in this '
                        f'process: item={offer.asin}, merchant={offer.merchant_id}'
                    )
                if restored_offer.merchant_id != offer.merchant_id:
                    raise RuntimeError(
                        'PDP merchant changed before Add: '
                        f'expected={offer.merchant_id}, '
                        f'loaded={restored_offer.merchant_id}'
                    )

                add_button = self._visible_cart_add_button()
                self._cart_add_attempted_offers.add(add_key)
                print(
                    '  [CART PRICE] Add-to-Cart once: '
                    f'item={offer.asin}, merchant={offer.merchant_id}'
                )
                if not self.click_element(
                    add_button, label='Cart price Add-to-Cart'
                ):
                    raise RuntimeError('Add-to-Cart click failed')
                response = self._wait_after_cart_add(offer.asin)
                print(f'  [CART PRICE] Add response: {response}')

                line = self._load_exact_cart_offer(offer)
                if line is None:
                    raise RuntimeError(
                        'exact ASIN+merchant row was not found after one Add: '
                        f'item={offer.asin}, merchant={offer.merchant_id}'
                    )
                if line.quantity != 1:
                    raise RuntimeError(
                        'new exact offer quantity must be 1: '
                        f'item={offer.asin}, quantity={line.quantity}'
                    )
                resolved_price = line.price
                resolved_source = 'cart_after_one_add_exact_offer'
                print(
                    '  [CART PRICE] Added exact offer kept in cart: '
                    f'item={offer.asin}, merchant={offer.merchant_id}, '
                    f'price={line.price}'
                )
        finally:
            restored_tree, _ = self._restore_exact_offer_pdp(
                product_url, offer
            )

        resolution = {
            'item': offer.asin,
            'price': resolved_price,
            'source': resolved_source,
            'trigger': trigger,
            'merchant': offer.merchant_id,
            'quantity': line.quantity,
        }
        return resolved_price, True, resolved_source, restored_tree, resolution

    def _handle_review_gate(self, item):
        """리뷰 로그인 게이트 감지 시 대응: 기록/스냅샷만 하고 계속 진행.

        재시작·쿠키 초기화·대기는 실측상 게이트를 풀지 못해 하지 않는다
        (모듈 상단 정책 주석 참고). 리뷰 백필은 STEP 4 / dt_update 모드 4 담당.
        """
        self.detail_report['review_gated_count'] = self.detail_report.get('review_gated_count', 0) + 1
        if self.detail_report['review_gated_count'] == 1:
            self.save_debug_html(f'review_gate_{item or "unknown"}')

    def crawl_detail(self, product):
        """상세 페이지 크롤링: 페이지 로드 → 가격/상태 추출 → TV 스펙 추출 → 리뷰 추출"""
        product['savings'] = None  # Never retain a previous run's savings badge.
        interstitial = None
        try:
            # ============================================================================================================
            # 상세페이지 진입 및 추출 준비
            # ============================================================================================================
            product_url = product.get('product_url')
            page_type = product.get('page_type') # page_type별로 캡처 갯수를 제한(main 10개 / bsr 10개)
            if not product_url:
                print(f"  [SKIP] product_url 없음 → 크롤링/저장 건너뜀")
                return None

            # Redirect handling may replace product['item'] with the landing ASIN.
            requested_asin = self.extract_item(product_url)

            # 현재 URL 저장 (로드 전)
            previous_url = self.page.url if self.page else None

            self.page.get(product_url)
            time.sleep(random.uniform(1.5, 2.5))

            handled_continue = []
            def check_continue():
                result = handle_product_interstitial(
                    self.page, product_url,
                    os.path.join(self.capture_base_dir, self.batch_id or 'unknown'),
                )
                if result is True:
                    handled_continue.append(True)
                return result

            recovered = self.recover_amazon_pages(continue_handler=check_continue)
            interstitial = bool(handled_continue)
            if not recovered:
                print(f"  [WARNING] Amazon 페이지 복구 실패 - 제품 스킵")
                raise Exception("Amazon recovery unresolved")
            self.resolve_loaded_product_url_for_tv(product, product_url, previous_url)
            if product.get('_detail_skip') == 'asin_mismatch':
                return product
            product_url = product.get('product_url')

            page_html = self.page.run_js('return document.documentElement.outerHTML')
            tree = html.fromstring(page_html)

            # item ID 추출 (Amazon 공통 URL 파서 사용)
            item = product.get('item') or self.extract_item(product_url)
            print(f"[item] item ID 추출 {'완료' if item else '실패'}")

            # 캡처 1: 상품 페이지 로드 후 (성공/실패 로그는 take_capture 내부에서 처리, 스킵 시 무로그)
            capture_allowed = self.should_take_capture(page_type)
            if capture_allowed and self.take_capture(item, 1):
                self.mark_capture_count(page_type)

            # =====================================================================================================
            # 필드별 추출
            # =====================================================================================================

            # ========== 1단계: 가격/상태 필드 ==========
            final_sku_price = self.extract_final_sku_price(tree)
            final_sku_price_source = (
                'xpath' if final_sku_price and '$' in final_sku_price else None
            )
            if not final_sku_price:
                final_sku_price = extract_pdp_body_price(self.page, item)
                if final_sku_price:
                    final_sku_price_source = 'pdp_body_price'

            if not final_sku_price_source:
                try:
                    (
                        final_sku_price,
                        used_cart_price,
                        cart_price_source,
                        tree,
                        cart_price_resolution,
                    ) = self.resolve_hidden_price_from_cart(
                        tree,
                        item,
                        product_url,
                        final_sku_price,
                    )
                    if used_cart_price:
                        final_sku_price_source = cart_price_source
                        self._record_cart_price_resolution(cart_price_resolution)
                        print(
                            f"  [CART PRICE] Hidden PDP resolved: "
                            f"item={item}, price={final_sku_price}, "
                            f"source={cart_price_source}"
                        )
                except CartPriceParseError as exc:
                    print(
                        f"  [WARNING] Exact cart price rejected: "
                        f"item={item}, reason={exc}"
                    )

            # 장바구니 확인 후 복원된 PDP DOM을 기준으로 리뷰 섹션을 판단한다.
            review_link_xpath = self.xpaths.get('review_link', {}).get('xpath')
            has_review_link = bool(
                review_link_xpath and tree.xpath(review_link_xpath)
            )
            original_sku_price = None
            if final_sku_price and '$' in final_sku_price:
                original_sku_price = self.extract_original_sku_price(tree, 'original_sku_price')
            product['savings'] = extract_page_savings(tree)
            sku_popularity = self.normalize_sku_popularity(
                self.safe_extract_chain(tree, 'sku_popularity')
            )
            detail_extracted_fields = set()
        
            if not product.get('delivery_availability'):
                delivery_availability = self.extract_delivery_field(tree, 'delivery_availability', separator=' ')
                if delivery_availability:
                    product['delivery_availability'] = delivery_availability
                    detail_extracted_fields.add('delivery_availability')

            if not product.get('fastest_delivery'):
                fastest_delivery = self.extract_delivery_field(tree, 'fastest_delivery', separator=' ')
                if fastest_delivery:
                    product['fastest_delivery'] = fastest_delivery
                    detail_extracted_fields.add('fastest_delivery')

            # number_of_units: PDP 소셜프루핑 뱃지에서 추출 (detail xpath:
            # //span[@id='social-proofing-faceout-title-tk_bought']). main/bsr 공통.
            #  - bsr: 기존대로 PDP 값으로 보정(덮어쓰기)
            #  - main 등: 리스팅에서 못 잡았으면 PDP에서 보강(fill-if-empty)
            # 리스팅 수집률이 main 4~41%로 불안정한데 PDP 추출은 bsr 82%로 안정적이라,
            # main도 PDP에서 뽑으면 동일 수준으로 회복된다.
            is_bsr = product.get('page_type') == 'bsr'
            if is_bsr or not product.get('number_of_units_purchased_past_month'):
                number_of_units_purchased_past_month_raw = self.safe_extract_chain(tree, 'number_of_units_purchased_past_month')
                number_of_units_purchased_past_month = self.convert_first_number(number_of_units_purchased_past_month_raw)
                if number_of_units_purchased_past_month:
                    product['number_of_units_purchased_past_month'] = number_of_units_purchased_past_month
                    detail_extracted_fields.add('number_of_units_purchased_past_month')

            # BSR 상세 페이지에서 할인 정보 보정 (bsr 전용 유지)
            if is_bsr:
                discount_type = self.safe_extract_chain_join(tree, 'discount_type', separator=' ')
                if discount_type:
                    product['discount_type'] = discount_type
                    detail_extracted_fields.add('discount_type')

            if not product.get('available_quantity_for_purchase'):
                available_quantity_for_purchase_raw = self.safe_extract_chain(tree, 'available_quantity_for_purchase')
                available_quantity_for_purchase = self.normalize_available_quantity_for_purchase(
                    available_quantity_for_purchase_raw
                )
                if available_quantity_for_purchase:
                    product['available_quantity_for_purchase'] = available_quantity_for_purchase
                    detail_extracted_fields.add('available_quantity_for_purchase')

            # ========== 2단계: TV 스펙 ==========
            found_section = self.scroll_to_section(
                ['product_information_section', 'technical_details_section'],
                label='TV 스펙 섹션',
            )
            if found_section == 'product_information_section':
                self.open_details_sections(['item_details_button', 'measurements_button'])
            tree = html.fromstring(self.page.html)
            if capture_allowed:
                self.take_capture(item, 2)

            # 마스터 테이블에서 기존 TV 스펙 조회
            mst_screen_size, mst_sku, mst_model_year = self.get_tv_specs_from_mst(item)

            sku, sku_source, page_sku = self.extract_sku(tree, mst_sku, found_section, self.product_type)
            landing_asin = self.extract_item(self.page.url)
            same_asin = page_identity_matches(tree, requested_asin, landing_asin)
            verified_model = None
            if same_asin and str(mst_sku or '').strip().lower() == 'sorry':
                verified_model = exact_item_model_number(tree)
                if verified_model:
                    sku, sku_source = verified_model, 'Item Model Number'
            product['_verified_sorry_model'] = verified_model
            page_model_year = self.extract_model_year(tree)
            model_year = mst_model_year or page_model_year
            model_year_source = "MST" if mst_model_year else ("Details" if page_model_year else None)

            screen_size, spec_source, page_screen_size = self.extract_screen_size(
                product.get('retailer_sku_name'),
                tree,
                mst_screen_size,
                requested_asin=requested_asin,
                landing_asin=landing_asin,
                redirect=product.get('redirect'),
            )
            evidence = getattr(self, '_last_screen_size_evidence', None)
            if isinstance(evidence, dict):
                product['_screen_size_unresolved'] = evidence.get('reason') in (
                    'asin_mismatch_or_unknown', 'screen_size_positions_conflict',
                )

            # ========== 3단계: 리뷰 관련 필드 ==========
            self.move_to_review_section(has_review_link)
            if capture_allowed:
                self.take_capture(item, 3)
            page_html = self.page.html
            tree = html.fromstring(page_html)

            # 진단용: 런당 첫 상품의 리뷰 섹션 시점 DOM 스냅샷 (장애 시 원인 즉시 확인용)
            if not self._first_detail_html_saved:
                self._first_detail_html_saved = True
                self.save_debug_html(f'detail_first_{item or "unknown"}')

            # 리뷰 없음 문구를 먼저 감지하고, 별점/별점 수는 한 번만 추출한다.
            no_review_keywords = ['no customer reviews', 'there are 0 customer reviews']
            page_text = tree.text_content().lower() if tree is not None else ''
            is_no_reviews = any(keyword in page_text for keyword in no_review_keywords)

            column_rating = None
            if os.getenv("DX_COLUMN_EVIDENCE_DIR") and not product.get("redirect") and not is_no_reviews:
                column_rating = amazon_observation(tree, item, product_url, self.page.url)

            star_rating = self.extract_star_rating(tree, 'star_rating')
            count_of_star_ratings = self.extract_count_of_star_rating(tree, 'count_of_star_ratings')

            if is_no_reviews:
                # 리뷰 없음인데 둘 다 미추출이면 기본값 할당, 하나만 추출되면 실패값으로 그대로 둔다.
                if not star_rating and not count_of_star_ratings:
                    star_rating = 'No customer reviews'
                    count_of_star_ratings = '0'

            summarized_review_content = self.safe_extract_chain(tree, 'summarized_review_content')

            detailed_review_content = None
            extracted_count = 0
            review_gated = False
            if is_no_reviews:
                print(f"  [리뷰] 리뷰 없음")
            else:
                print(f"  [리뷰] 상품 상세페이지에서 추출 중...")
                detailed_review_content, extracted_count, review_gated = self.extract_reviews_with_retry(
                    tree, max_reviews=20, page_html=page_html
                )
                print(f"  [리뷰] 상품 상세페이지 추출 완료: {extracted_count}건")
                if review_gated:
                    self._handle_review_gate(item)

            # 결합된 데이터
            combined_data = product.copy()
            combined_data.update({
                'item': item,
                'redirect': product.get('redirect', False),
                'sku': sku,
                'star_rating': star_rating,
                'count_of_star_ratings': count_of_star_ratings,
                'final_sku_price': final_sku_price,
                'original_sku_price': original_sku_price,
                'discount_type': product.get('discount_type'),
                'sku_popularity': sku_popularity,
                'number_of_units_purchased_past_month': product.get('number_of_units_purchased_past_month'),
                'model_year': model_year,
                'screen_size': screen_size,
                'summarized_review_content': summarized_review_content,
                'detailed_review_content': detailed_review_content,
            })

            if column_rating:
                combined_data["_column_rating_observation"] = column_rating

            # 마스터 vs 이번 상세 크롤링 결과 비교 — 다르면 누적 (run() 끝에 일괄 출력)
            has_sku_diff = mst_sku and page_sku and mst_sku != page_sku
            has_screen_size_diff = mst_screen_size and page_screen_size and mst_screen_size != page_screen_size
            has_model_year_diff = mst_model_year and page_model_year and mst_model_year != page_model_year
            if has_sku_diff or has_screen_size_diff or has_model_year_diff:
                self.spec_diffs.append({
                    'item': item,
                    'mst_sku': mst_sku,
                    'page_sku': page_sku,
                    'mst_screen_size': mst_screen_size,
                    'screen_size': page_screen_size,
                    'mst_model_year': mst_model_year,
                    'page_model_year': page_model_year,
                })

            # ──── 결과 요약 (트리 구조) ────
            print(f"\n──── 결과 요약 ────")
            print(f"  ├─ item: {item or '-'}")
            print(f"  ├─ sku: {f'{sku} (출처: {sku_source})' if sku and sku_source else (sku or '-')}")
            print(
                f"  ├─ final_sku_price: "
                f"{f'{final_sku_price} (출처: {final_sku_price_source})' if final_sku_price_source else (final_sku_price or '-')}"
            )
            print(f"  ├─ original_sku_price: {original_sku_price or '-'}")
            print(f"  ├─ savings: {product.get('savings') or '-'}")
            print(f"  ├─ star_rating: {star_rating or '-'}")
            print(f"  ├─ count_of_star_ratings: {count_of_star_ratings or '-'}")
            print(f"  ├─ sku_popularity: {sku_popularity or '-'}")
            if 'number_of_units_purchased_past_month' in detail_extracted_fields:
                print(f"  ├─ number_of_units_purchased_past_month: {product.get('number_of_units_purchased_past_month') or '-'}")
            if 'discount_type' in detail_extracted_fields:
                print(f"  ├─ discount_type: {product.get('discount_type') or '-'}")
            if 'delivery_availability' in detail_extracted_fields:
                print(f"  ├─ delivery_availability: {product.get('delivery_availability') or '-'}")
            if 'fastest_delivery' in detail_extracted_fields:
                print(f"  ├─ fastest_delivery: {product.get('fastest_delivery') or '-'}")
            if 'available_quantity_for_purchase' in detail_extracted_fields:
                print(f"  ├─ available_quantity_for_purchase: {product.get('available_quantity_for_purchase') or '-'}")
            print(f"  ├─ model_year: {f'{model_year} (출처: {model_year_source})' if model_year and model_year_source else (model_year or '-')}")
            print(f"  ├─ screen_size: {f'{screen_size} (출처: {spec_source})' if screen_size and spec_source else (screen_size or '-')}")
            print(f"  ├─ summarized_review_content: {'있음' if summarized_review_content else '-'}")
            print(f"  └─ detailed_review_content: {extracted_count}개{' (로그인 게이트)' if review_gated else ''}")

            if interstitial:
                print(f'[CONTINUE SHOPPING] detail extraction completed: item={item}', flush=True)
            return combined_data

        except Exception as e:
            if interstitial:
                record_continue_failure(
                    self.page, os.path.join(self.capture_base_dir, self.batch_id or 'unknown'),
                    f'detail extraction failed: {type(e).__name__}: {e}',
                )
            error_msg = str(e).lower()
            print(f"[ERROR] Detail crawl failed: {e}")
            
            # 타임아웃/리다이렉트/복구 실패는 run()의 전용 분기에서 처리한다.
            if (
                isinstance(e, (BrowserConnectError, ContextLostError, PageDisconnectedError, WebDriverException, TimeoutError,
                               ContinueShoppingRetry, ContinueShoppingBlocked))
                or "timeout" in error_msg
                or "time out" in error_msg
                or "redirect detected" in error_msg
                or "amazon recovery unresolved" in error_msg
            ):
                raise

            return product

    # ========================================================================
    # Save
    # ========================================================================
    def upsert_item_mst(self, product):
        """tv_item_mst 테이블에 INSERT 또는 UPDATE
        - 조회 결과 없음 → INSERT (sku, screen_size)
        - 조회 결과 있음 → 기존 값이 NULL/빈값인 필드만 UPDATE
        """
        item = product.get('item')
        if not item:
            return

        if not self.ensure_db_connection():
            print(f"[ERROR] upsert_item_mst skipped (no DB): {item}")
            return

        try:
            cursor = self.db_conn.cursor()
            new_sku = product.get('sku') or 'no sku'
            product_url = product.get('product_url')
            new_screen_size = product.get('screen_size') or None
            new_model_year = product.get('model_year') or None

            # 기존 데이터 조회
            cursor.execute("""
                SELECT sku, screen_size, model_year FROM tv_item_mst
                WHERE item = %s AND account_name = %s
            """, (item, self.account_name))

            row = cursor.fetchone()

            if row is None:
                # 조회 결과 없음 → INSERT
                cursor.execute("""
                    INSERT INTO tv_item_mst (item, account_name, sku, product_url, screen_size, model_year)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (item, self.account_name, new_sku, product_url, new_screen_size, new_model_year))
                self.db_conn.commit()
                print(f"  → DB: ITEM_MST INSERT")
            else:
                # 기존 값이 없는 필드만 업데이트
                existing_sku, existing_screen_size, existing_model_year = row
                updates = []
                params = []
                existing_sku_value = str(existing_sku).strip() if existing_sku else ''
                verified_model = product.get('_verified_sorry_model')
                if (existing_sku_value.lower() == 'sorry' and verified_model
                        and new_sku == verified_model):
                    cursor.execute("""
                        UPDATE tv_item_mst SET sku = %s, updated_at = %s
                        WHERE item = %s AND account_name = %s AND is_product = TRUE
                          AND lower(btrim(sku)) = 'sorry'
                          AND (SELECT count(*) FROM tv_item_mst
                               WHERE item = %s AND account_name = %s AND is_product = TRUE) = 1
                    """, (verified_model, datetime.now(), item, self.account_name,
                          item, self.account_name))
                    self.db_conn.commit()
                can_update_sku = (
                    new_sku
                    and existing_sku_value.lower() in ('', 'no sku')
                    and existing_sku_value.lower() != new_sku.lower()
                )

                if can_update_sku:
                    updates.append("sku = %s")
                    params.append(new_sku)
                if not existing_screen_size and new_screen_size:
                    updates.append("screen_size = %s")
                    params.append(new_screen_size)
                if not existing_model_year and new_model_year:
                    updates.append("model_year = %s")
                    params.append(new_model_year)

                if updates:
                    # 업데이트할 필드와 값 저장 (로그용)
                    updated_info = []
                    if can_update_sku:
                        updated_info.append(f"sku={new_sku}")
                    if not existing_screen_size and new_screen_size:
                        updated_info.append(f"screen_size={new_screen_size}")
                    if not existing_model_year and new_model_year:
                        updated_info.append(f"model_year={new_model_year}")

                    updates.append("product_url = %s")
                    params.append(product_url)
                    updates.append("updated_at = %s")
                    params.append(datetime.now())
                    params.extend([item, self.account_name])

                    cursor.execute(f"""
                        UPDATE tv_item_mst SET {', '.join(updates)}
                        WHERE item = %s AND account_name = %s
                    """, params)
                    self.db_conn.commit()
                    print(f"  → DB: ITEM_MST UPDATE ({', '.join(updated_info)})")
                else:
                    pass  # ITEM_MST 업데이트할 필드 없음
            cursor.close()

        except Exception as e:
            print(f"[ERROR] upsert_item_mst failed: {item}: {e}")
            self.safe_rollback()

    def save_to_retail_com(self, product):
        """DB 저장: 1개씩 INSERT.

        컬럼 구성: EXTRACTED_FIELDS (추출) + PASSTHROUGH_FIELDS (전달) + SAVE_META_FIELDS (저장 메타)
        새 추출 필드 추가 시 EXTRACTED_FIELDS 리스트에만 추가하면 INSERT/UPDATE 모두 자동 반영.
        """
        if not product:
            return False

        self.ensure_listing_item(product)
        if not self._item_url_consistent(product):
            print(f"[ERROR] DB save skipped: item/URL ASIN mismatch or unverifiable: {product.get('item')}")
            return False
        if 'redirect' not in product:
            product['redirect'] = False

        if not self.ensure_db_connection():
            print(f"[ERROR] DB save skipped (no DB): {product.get('item')}")
            return False

        try:
            cursor = self.db_conn.cursor()

            # 테스트 모드면 test_tv_retail_com, 통합 크롤러면 tv_retail_com
            table_name = 'test_tv_retail_com' if self.test_mode else 'tv_retail_com'

            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            save_meta = {
                field: (
                    now if source == 'CURRENT_TIMESTAMP'
                    else getattr(self, source) if hasattr(self, source)
                    else source
                )
                for field, source in self.SAVE_META_FIELDS.items()
            }
            insert_data = {
                **build_amazon_extracted_data(product, self.EXTRACTED_FIELDS),
                **{field: product.get(field) for field in self.PASSTHROUGH_FIELDS},
                **save_meta,
            }

            columns = list(insert_data.keys())
            values = list(insert_data.values())
            placeholders = ', '.join(['%s'] * len(columns))
            insert_query = f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({placeholders})"

            cursor.execute(insert_query, values)
            self.db_conn.commit()
            cursor.close()
            if not self.test_mode and product.get("_column_rating_observation"):
                self._column_ratings.record(product, now)
            return True

        except Exception as e:
            print(f"[ERROR] DB save failed: {product.get('item')}: {e}")
            traceback.print_exc()
            self.safe_rollback()
            return False

    # ========================================================================
    # Session / Defense
    # ========================================================================
    # ========================================================================
    # Item / MST
    # ========================================================================
    def get_tv_specs_from_mst(self, item):
        """마스터 테이블에서 TV 고정 스펙과 SKU를 조회한다."""
        if not item:
            return None, None, None

        if not self.ensure_db_connection():
            print("  [WARNING] get_tv_specs_from_mst skipped (no DB)")
            return None, None, None

        try:
            cursor = self.db_conn.cursor()
            cursor.execute("""
                SELECT screen_size, sku, model_year FROM tv_item_mst
                WHERE item = %s AND account_name = %s AND is_product = TRUE
            """, (item, self.account_name))
            row = cursor.fetchone()
            cursor.close()

            if row:
                return row[0], row[1], row[2]
            return None, None, None
        except Exception as e:
            self.safe_rollback()
            print(f"  [WARNING] get_tv_specs_from_mst failed: {e}")
            return None, None, None
    # ========================================================================
    # Extract Helpers
    # ========================================================================
    def extract_model_year(self, *trees):
        """DB XPath 기준으로 model_year 추출.

        1. Details tree → 상세페이지 본문 tree 순으로 XPath chain 추출
        2. "2022/2023"처럼 연도 범위이면 더 큰 연도 선택
        3. 4자리 연도만 최종 model_year로 반환
        """
        for tree in trees:
            if tree is None:
                continue

            try:
                year_text = self.safe_extract_chain(tree, 'model_year')
                if not year_text:
                    continue

                year_text = str(year_text).strip()

                if '/' in year_text:
                    year_numbers = [
                        int(year.strip())
                        for year in year_text.split('/')
                        if year.strip().isdigit() and len(year.strip()) == 4
                    ]
                    if year_numbers:
                        return str(max(year_numbers))

                match = re.search(r'\b(\d{4})\b', year_text)
                if match:
                    return match.group(1)

            except Exception as e:
                print(f"  [WARNING] extract_model_year failed: {e}")

        return None

    def extract_screen_size(self, retailer_sku_name, tree, mst_screen_size,
                            requested_asin=None, landing_asin=None, redirect=None):
        """Select verified option/title, page Screen Size, or master fallback."""
        fallback = None
        if (tree is not None and page_identity_matches(tree, requested_asin, landing_asin)
                and not page_screen_sizes(tree)):
            fallback = self.safe_extract_chain(tree, 'screen_size')
        if tree is None:
            self._last_screen_size_evidence = {'reason': 'asin_mismatch_or_unknown'}
            return None, None, None
        result, source, page_size, evidence = choose_screen_size(
            tree, retailer_sku_name, mst_screen_size, requested_asin, landing_asin, fallback,
        )
        evidence['redirect'] = redirect
        self._last_screen_size_evidence = evidence
        print(f"  [SCREEN_SIZE] {evidence!r} result={result!r} source={source!r}")
        return result, source, page_size

    def extract_screen_size_by_regex(self, text, pattern, source):
        """정규식으로 screen_size 숫자를 추출해 'N inches'로 반환한다."""
        try:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                size_number = match.group(1)
                if 10 <= float(size_number) <= 150:
                    return f"{size_number} inches"
        except Exception as e:
            print(f"  [WARNING] extract_screen_size {source} regex failed: {e}")
        return None

def main():
    """개별 실행 진입점 (테스트 모드, 기본 배치 ID 사용)"""
    crawler = AmazonTVDetailCrawler(
        batch_id=None,
        test_mode=True,
        require_amazon_login=True,
    )
    crawler.run()
    input("Press Enter to exit...")


if __name__ == '__main__':
    main()
