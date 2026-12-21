"""
Walmart TV 통합 크롤러 (운영용)

================================================================================
실행 흐름: Main → BSR → Detail
================================================================================
STEP 1. Main   - 검색 결과 페이지에서 제품 목록 수집 (최대 300개)
STEP 2. BSR    - Best Seller 페이지에서 제품 목록 수집 (최대 100개)
STEP 3. Detail - 수집된 모든 제품의 상세 페이지 크롤링

================================================================================
주요 특징
================================================================================
- 동일한 batch_id로 전체 파이프라인 실행
- MAIN 300건, BSR 100건과 순위를 DB에서 검증한 뒤 상세 수집
- 기존 배치는 목록을 변경하지 않고 미저장 상세만 재개

================================================================================
사용법
================================================================================
# 처음부터 실행
python wmart_tv_crawl.py

# 목록이 완성된 배치의 상세 재개
python wmart_tv_crawl.py --resume-from detail --batch-id w_20250123_143045

================================================================================
저장 테이블
================================================================================
- Main/BSR     → wmart_tv_product_list (제품 목록)
- Detail       → tv_retail_com (상세 정보 + 리뷰)
"""

import sys
import os
import argparse
import errno
import traceback
import time
import re
import smtplib
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path
from tempfile import gettempdir
from datetime import datetime
import pytz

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

from walmart.tv.listing_quota import MAIN_TARGET, BSR_TARGET, check_listings
from walmart.tv.wmart_tv_main import WalmartTVMainCrawler
from walmart.tv.wmart_tv_bsr import WalmartTVBSRCrawler
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler
from walmart.tv.wmart_tv_render import WalmartTVBrowserRenderer
from common.base_crawler import BaseCrawler
from common.alert_hhp_monitor import format_elapsed_time
from common.tv_collection_receipt import tv_collection_receipt
from config import EMAIL_CONFIG


def email_config_value(cfg, *keys, default=None):
    for key in keys:
        value = cfg.get(key)
        if value not in (None, ''):
            return value
    return default


def email_recipients(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r'[;,]', value) if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(part).strip() for part in value if str(part).strip()]
    return [str(value).strip()]


def concise_elapsed_time(seconds):
    elapsed = format_elapsed_time(seconds)
    match = re.search(r'\(([^()]*)\)\s*$', elapsed)
    return match.group(1) if match else elapsed


def email_config_bool(value, default=False):
    if value in (None, ''):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'y', 'on')
    return bool(value)


RUN_ERROR_STAGE_LABELS = {
    'detail': '상세페이지 처리 오류',
    'detail_save_rejected': '검증된 상세 데이터 저장 실패',
    'detail_update': '상세 데이터 업데이트 실패',
    'listing_fallback_save_failed': '목록 데이터 대체 저장 실패',
    'db_save_conflict': '기존 DB 값과 복구 대상 값 불일치',
    'save_snapshot_conflict': '최초 보관값과 재시도 값 불일치',
    'save_recovery_file': '실패 데이터 파일 보관 오류',
    'recovery_file_cleanup': 'DB 적재 성공·복구 파일 정리 필요',
}

DETAIL_RECOVERY_REASON_LABELS = {
    'review_scope_mismatch': '다른 상품 리뷰 응답 또는 상품 범위 불일치로 상세 복구 실패',
    'review_incomplete': '리뷰 본문 수집 불완전으로 상세 복구 실패',
    'review_page_missing': '필수 리뷰 페이지 응답 누락으로 상세 복구 실패',
    'price_missing': '가격 누락으로 상세 복구 실패',
    'redirect_mismatch': '상품 범위 불일치로 상세 복구 실패',
    'item_missing': '상품 번호 누락으로 상세 복구 실패',
    'no_candidate_url': '상세페이지 주소 누락으로 상세 복구 실패',
    'no_next_data': '상세페이지 데이터 응답 없음으로 상세 복구 실패',
    'worker_exception': '상세 수집 작업 오류로 상세 복구 실패',
    'invalid_recovery_source': '허용되지 않은 복구 응답으로 상세 복구 실패',
    'unknown': '원인을 확인할 수 없는 상세 복구 실패',
}


def walmart_tv_run_error_label(item):
    """Return a Korean operator-facing label without replacing raw diagnostics."""
    stage = str((item or {}).get('stage') or '').strip()
    message = str((item or {}).get('message') or '').strip()
    message_lower = message.lower()

    if stage.startswith('review_page') and stage.endswith('_next_data'):
        return '필수 리뷰 페이지 실패'

    if stage == 'review_scope_mismatch':
        if 'item mismatch' in message_lower:
            return '다른 상품 리뷰 응답 감지'
        return '상품 범위 불일치'

    if stage == 'detail_zenrows_recovery_exhausted':
        match = re.search(r'(?:^|;\s*)reason=([^;\s]+)', message_lower)
        reason = match.group(1) if match else 'unknown'
        return DETAIL_RECOVERY_REASON_LABELS.get(
            reason,
            f'상세 복구 실패(미분류 원인: {reason})',
        )

    return RUN_ERROR_STAGE_LABELS.get(stage, '기타 수집 오류')


def build_walmart_tv_email_report(crawl_results, detail_report, log_file, elapsed, failed_stages, error_message=None):
    detail_report = detail_report or {}
    redirects = detail_report.get('redirects') or []
    run_errors = detail_report.get('run_errors') or []
    review_mismatches = detail_report.get('review_mismatches') or []
    file_pending = detail_report.get('recovery_file_pending', 0)

    main_result = crawl_results.get('main') if crawl_results else None
    bsr_result = crawl_results.get('bsr') if crawl_results else None
    main_records = detail_report.get('main_records')
    bsr_records = detail_report.get('bsr_records')
    if main_records is None and isinstance(main_result, dict):
        main_records = main_result.get('records', 0)
    if bsr_records is None and isinstance(bsr_result, dict):
        bsr_records = bsr_result.get('records', 0)

    detail_records = detail_report.get('detail_records', 0)
    saved_records = detail_report.get('saved_records', 0)
    target_records = detail_report.get('target_records')
    target_records = saved_records if target_records is None else target_records
    has_sos = bool(error_message or failed_stages)
    # detail 미수집(리스팅 정보만 저장) 비율이 높으면 경고로 승격 — CAPTCHA 등으로 상세가
    # 통째로 막힌 런이 조용히 'No issues'로 넘어가는 사각지대 방지 (detail 0이거나 절반 이상 누락).
    undetailed_records = max(saved_records - detail_records, 0)
    unsaved_records = max(target_records - saved_records, 0)
    missing_detail_records = max(target_records - detail_records, 0)
    detail_blocked = missing_detail_records > 0
    listing_shortfall = [
        name.upper() for name, result in (('main', main_result), ('bsr', bsr_result))
        if isinstance(result, dict) and result.get('partial')
    ]
    has_warning = bool(
        redirects or run_errors or review_mismatches or detail_blocked or file_pending or listing_shortfall
    )
    severity = 'sos' if has_sos else ('warning' if has_warning else 'ok')

    lines = [
        'product: TV',
        f"main records: {main_records or 0}",
        f"bsr records: {bsr_records or 0}",
        f"detail targets: {target_records}",
        f"detail records: {detail_records}",
        f"db insert rows: {saved_records}",
        f"elapsed: {concise_elapsed_time(elapsed)}",
        '',
    ]

    if severity == 'ok':
        lines.append('No issues')
        return '\n'.join(lines) + '\n', severity

    lines.append('SOS' if severity == 'sos' else 'WARNING')
    if error_message:
        lines.append(f'- 치명적 실행 오류 / fatal error: {error_message}')
    if failed_stages:
        lines.append(f"- 실패 단계 / failed stages: {', '.join(failed_stages)}")
    if listing_shortfall:
        lines.append(f"- 목록 목표 수량 미달 / listing quota not reached: {', '.join(listing_shortfall)}")
    if file_pending:
        lines.append(f'- DB 적재 성공·복구 파일 정리 필요: {file_pending}건 (상품 미적재 건수와 별도)')
    if detail_blocked:
        lines.append(
            f"- 상세페이지 수집 누락 / detail missing: "
            f"{missing_detail_records}/{target_records} target URLs "
            f"did not produce validated detail rows "
            f"(unsaved={unsaved_records}, listing_only={undetailed_records})"
        )
    if run_errors:
        lines.append(f"- 실행 오류 / run errors: {len(run_errors)}")
        for item in run_errors[:20]:
            lines.append(
                f"  - {walmart_tv_run_error_label(item)} | "
                f"stage={item.get('stage')} url={item.get('url') or ''} "
                f"message={item.get('message')}"
            )
    if review_mismatches:
        lines.append(
            "- 상품페이지 리뷰 수와 수집 리뷰 본문 수 불일치: "
            f"{len(review_mismatches)}건"
        )
        for item in review_mismatches[:20]:
            lines.append(
                f"  - PDP reviews={item.get('pdp_review_count')}, "
                f"expected bodies={item.get('expected_review_bodies')}, "
                f"collected bodies={item.get('collected_review_bodies')} "
                f"url={item.get('url') or ''}"
            )
    if redirects:
        lines.append(f"- 상품 주소 변경 감지 / redirects: {len(redirects)}")
        for item in redirects[:50]:
            lines.append(
                f"  - {item.get('url') or ''} ({item.get('decision')}) "
                f"message={item.get('message')}"
            )
    return '\n'.join(lines) + '\n', severity


def send_walmart_tv_email_report(subject, body):
    cfg = dict(EMAIL_CONFIG or {})
    server = email_config_value(cfg, 'smtp_server', 'smtp_host', 'host')
    port = int(email_config_value(cfg, 'smtp_port', 'port', default=587))
    sender = email_config_value(cfg, 'sender_email', 'from_email', 'username', 'user')
    password = email_config_value(cfg, 'sender_password', 'password')
    recipients = email_recipients(email_config_value(
        cfg, 'receiver_email', 'receiver_emails', 'to_email', 'to'))
    use_ssl = email_config_bool(email_config_value(cfg, 'use_ssl', 'smtp_ssl'), default=(port == 465))
    use_tls = email_config_bool(email_config_value(cfg, 'use_tls', 'starttls'), default=(not use_ssl))
    username = email_config_value(cfg, 'smtp_username', 'username', 'user', default=sender)

    missing = [
        name for name, value in (
            ('smtp_server', server),
            ('sender_email', sender),
            ('receiver_email', recipients),
        )
        if not value
    ]
    if missing:
        print(f"[email] skipped: missing EMAIL_CONFIG keys: {', '.join(missing)}")
        return False

    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = str(sender)
    message['To'] = ', '.join(recipients)
    message.set_content(body)

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(str(server), port, timeout=60) as smtp:
                if username and password:
                    smtp.login(str(username), str(password))
                smtp.send_message(message)
        else:
            with smtplib.SMTP(str(server), port, timeout=60) as smtp:
                if use_tls:
                    smtp.starttls()
                if username and password:
                    smtp.login(str(username), str(password))
                smtp.send_message(message)
    except Exception as e:
        print(f"[email] failed: {e}")
        return False

    print(f"[email] sent: {subject} -> {', '.join(recipients)}")
    return True


class WalmartTVIntegratedCrawler:
    """Walmart TV 통합 크롤러 (운영용)"""

    def __init__(self, resume_from=None, batch_id=None):
        """
        Args:
            resume_from: 호환용 재개 옵션. 기존 배치는 상세만 재개
            batch_id: 재시작 시 사용할 배치 ID
        """
        self.account_name = 'Walmart'
        self.batch_id = batch_id
        self.start_time_kst = None
        self.start_time_server = None
        self.end_time = None
        self.resume_from = resume_from
        self.base_crawler = BaseCrawler()
        self.korea_tz = pytz.timezone('Asia/Seoul')

    def run(self):
        """통합 크롤러 실행. Returns: bool"""
        self.start_time_kst = datetime.now(self.korea_tz)
        self.start_time_server = datetime.now()

        # Any explicit batch ID is read-only for listings, including legacy resume options.
        resuming = bool(self.batch_id or self.resume_from)
        if resuming and not self.batch_id:
            return False
        if not self.batch_id:
            self.batch_id = self.base_crawler.generate_batch_id(self.account_name)

        # 로깅 시작 (콘솔 출력을 파일에도 저장)
        log_file = self.base_crawler.start_logging(self.batch_id)

        print("\n" + "="*60)
        print("Walmart TV Integrated Crawler (Production)")
        print("="*60)
        print(f"batch_id: {self.batch_id}")
        print(f"[BATCH START] batch={self.batch_id} pid={os.getpid()} at={self.start_time_kst.isoformat(timespec='seconds')}")
        if log_file:
            print(f"log_file: {log_file}")
        if self.resume_from:
            print(f"resume_from: {self.resume_from}")

        crawl_results = {'main': None, 'bsr': None, 'detail': None}
        detail_report = None
        detail_crawler = None
        renderer = WalmartTVBrowserRenderer(
            setup_zip=False, retry_once=True, summarize_location=True, capture_similar=True,
        )
        batch_status = 'failed'
        receipt = tv_collection_receipt('Walmart', self.batch_id, resumed=resuming)
        listing_error = None
        check = None

        try:
            # 결과: {'stage': {'success': bool, 'duration': float}} 형태로 저장
            # STEP 1: Main
            if not resuming:
                print(f"\n[STEP 1/3] Main Crawler...")
                print(f"[STAGE START] stage=main at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}")
                stage_start = time.monotonic()
                try:
                    main_crawler = WalmartTVMainCrawler(test_mode=False, batch_id=self.batch_id)
                    main_crawler._integrated_renderer = renderer
                    success = main_crawler.run()
                    crawl_results['main'] = {
                        'success': success,
                        'partial': main_crawler.stats.get('quota_met') is False,
                        'duration': time.monotonic() - stage_start,
                        'records': main_crawler.stats.get('saved', 0),
                        'stats': dict(main_crawler.stats),
                    }
                except Exception as e:
                    print(f"[ERROR] Main: {e}")
                    traceback.print_exc()
                    crawl_results['main'] = {'success': False, 'duration': time.monotonic() - stage_start}
                result = crawl_results['main']
                print(
                    f"[STAGE END] stage=main ok={result['success']} partial={result.get('partial', False)} "
                    f"rows={result.get('records', 0)} elapsed_s={result['duration']:.1f} "
                    f"at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}"
                )
            else:
                crawl_results['main'] = 'skipped'

            # STEP 2: BSR
            if not resuming:
                print(f"\n[STEP 2/3] BSR Crawler...")
                print(f"[STAGE START] stage=bsr at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}")
                stage_start = time.monotonic()
                try:
                    bsr_crawler = WalmartTVBSRCrawler(test_mode=False, batch_id=self.batch_id)
                    bsr_crawler._integrated_renderer = renderer
                    success = bsr_crawler.run()
                    crawl_results['bsr'] = {
                        'success': success,
                        'partial': bsr_crawler.stats.get('quota_met') is False,
                        'duration': time.monotonic() - stage_start,
                        'records': bsr_crawler.stats.get('updated', 0) + bsr_crawler.stats.get('inserted', 0),
                        'stats': dict(bsr_crawler.stats),
                    }
                except Exception as e:
                    print(f"[ERROR] BSR: {e}")
                    traceback.print_exc()
                    crawl_results['bsr'] = {'success': False, 'duration': time.monotonic() - stage_start}
                result = crawl_results['bsr']
                print(
                    f"[STAGE END] stage=bsr ok={result['success']} partial={result.get('partial', False)} "
                    f"rows={result.get('records', 0)} elapsed_s={result['duration']:.1f} "
                    f"at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}"
                )
            else:
                crawl_results['bsr'] = 'skipped'

            check = check_listings(self.batch_id)
            if resuming:
                print('[RESUME] Existing listings are read-only. Checking eligibility for details.')
            stages_ok = resuming or all(
                crawl_results[kind].get('success') and not crawl_results[kind].get('partial')
                and crawl_results[kind].get('records') == target
                for kind, target in (('main', MAIN_TARGET), ('bsr', BSR_TARGET))
            )
            # STEP 3: Detail
            if stages_ok and check.valid:
                print(f"\n[STEP 3/3] Detail Crawler...")
                print(f"[STAGE START] stage=detail at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}")
                stage_start = time.monotonic()
                try:
                    detail_crawler = WalmartTVDetailCrawler(batch_id=self.batch_id, test_mode=False)
                    detail_crawler._browser_renderer = renderer
                    success = detail_crawler.run()
                    detail_report = dict(detail_crawler.detail_report)
                    partial = (
                        not success
                        and detail_report.get('all_targets_processed')
                        and detail_report.get('saved_records', 0) > 0
                    )
                    crawl_results['detail'] = {
                        'success': bool(success or partial),
                        'partial': bool(partial),
                        'duration': time.monotonic() - stage_start,
                        'records': detail_report.get('saved_records', 0),
                        'stats': detail_report,
                    }
                except Exception as e:
                    print(f"[ERROR] Detail: {e}")
                    traceback.print_exc()
                    crawl_results['detail'] = {'success': False, 'duration': time.monotonic() - stage_start}
                result = crawl_results['detail']
                print(
                    f"[STAGE END] stage=detail ok={result['success']} partial={result.get('partial', False)} "
                    f"rows={result.get('records', 0)} elapsed_s={result['duration']:.1f} "
                    f"at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}"
                )
            else:
                listing_error = (f'Listing check failed: MAIN {check.main}/{MAIN_TARGET}, '
                                 f'BSR {check.bsr}/{BSR_TARGET}. Detail and recovery blocked.')
                print(f'[DETAIL SKIP] {listing_error}')
                crawl_results['detail'] = 'skipped'
                detail_report = {'main_records': check.main, 'bsr_records': check.bsr}

            # 결과 출력
            self.end_time = datetime.now()
            elapsed = (self.end_time - self.start_time_server).total_seconds()

            print("\n" + "="*60)
            print(f"수집·적재 단계 결과 ({elapsed/60:.1f}분)")
            for step, result in crawl_results.items():
                if result == 'skipped':
                    status = "SKIP"
                elif isinstance(result, dict):
                    status = "PARTIAL" if result.get('partial') else "OK" if result.get('success') else "FAIL"
                else:
                    status = "FAIL"
                print(f"  {step}: {status}")
            print("="*60)

            # 이메일 알림 발송
            failed_stages = [
                k for k, v in crawl_results.items()
                if isinstance(v, dict) and v.get('success') is False
            ]
            body, severity = build_walmart_tv_email_report(
                crawl_results=crawl_results,
                detail_report=detail_report,
                log_file=log_file,
                elapsed=elapsed,
                failed_stages=failed_stages,
                error_message=listing_error,
            )
            subject = '[USA] WMART TV crawling report'
            if severity == 'sos':
                subject = 'SOS ' + subject
            elif severity == 'warning':
                subject = 'WARNING ' + subject
            send_walmart_tv_email_report(subject, body)

            if listing_error:
                if check.main or check.bsr:
                    batch_status = 'partial'
                return False
            if failed_stages:
                return False
            batch_status = 'partial' if any(
                isinstance(result, dict) and result.get('partial')
                for result in crawl_results.values()
            ) else 'ok'
            return True

        except KeyboardInterrupt:
            batch_status = 'interrupted'
            if detail_crawler is not None:
                detail_report = detail_crawler.detail_report
            raise

        except Exception as e:
            print(f"\n[ERROR] Integrated crawler failed: {e}")
            traceback.print_exc()

            # 예외 발생 시에도 이메일 알림 발송
            self.end_time = datetime.now()
            elapsed = (self.end_time - self.start_time_server).total_seconds() if self.start_time_server else 0
            body, severity = build_walmart_tv_email_report(
                crawl_results=crawl_results,
                detail_report=detail_report,
                log_file=log_file,
                elapsed=elapsed,
                failed_stages=['Fatal error'],
                error_message=str(e),
            )
            subject = '[USA] WMART TV crawling report'
            if severity == 'sos':
                subject = 'SOS ' + subject
            elif severity == 'warning':
                subject = 'WARNING ' + subject
            send_walmart_tv_email_report(subject, body)

            return False
        finally:
            receipt.close(complete=batch_status == 'ok')
            renderer.close()
            renderer.print_location_summary()
            detail = detail_report or {}
            print(
                f"[BATCH END] batch={self.batch_id} pid={os.getpid()} status={batch_status} "
                f"detail_target={detail.get('target_records', 0)} "
                f"detail_saved={detail.get('saved_records', 0)} "
                f"detail_verified={detail.get('detail_records', 0)} "
                f"at={datetime.now(self.korea_tz).isoformat(timespec='seconds')}",
                flush=True,
            )
            try:
                from walmart.tv.walmart_tv_telegram import send
                stages = {
                    kind: {'saved': getattr(check, kind), 'target': target}
                    for kind, target in (('main', MAIN_TARGET), ('bsr', BSR_TARGET))
                } if check is not None else {}
                alert = {
                    'state': 'complete' if batch_status == 'ok' else batch_status,
                    'batch_id': self.batch_id, 'stages': stages,
                    'errors': [{'stage': 'listing', 'error': listing_error}] if listing_error else [],
                    'pending_details': max(0, (detail.get('target_records') or 0) - (detail.get('saved_records') or 0)),
                }
                print(f'[TELEGRAM] {send(alert, log_file)}', flush=True)
            except Exception as exc:
                print(f'[TELEGRAM ERROR] error={type(exc).__name__}', flush=True)
            finally:
                self.base_crawler.stop_logging()


@contextmanager
def batch_lock(path):
    """Keep one integrated Walmart TV process active per scheduler account."""
    with path.open('a+b') as lock_file:
        try:
            if os.name == 'nt':
                import msvcrt
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        yield True


def main():
    """운영용 통합 크롤러 진입점"""
    parser = argparse.ArgumentParser(description='Walmart TV Integrated Crawler (Production)')
    parser.add_argument('--resume-from', type=str, choices=['main', 'bsr', 'detail'])
    parser.add_argument('--batch-id', type=str)
    args = parser.parse_args()

    if args.resume_from and not args.batch_id:
        print("[ERROR] --batch-id is required when using --resume-from")
        exit(1)

    with batch_lock(Path(gettempdir()) / 'samsung-dx-sea-walmart-tv.lock') as acquired:
        if not acquired:
            print(f"[BATCH SKIP] reason=already_running pid={os.getpid()}", flush=True)
            raise SystemExit(75)
        crawler = WalmartTVIntegratedCrawler(resume_from=args.resume_from, batch_id=args.batch_id)
        try:
            success = crawler.run()
        except KeyboardInterrupt:
            raise SystemExit(130) from None
    exit(0 if success else 1)


if __name__ == '__main__':
    main()
