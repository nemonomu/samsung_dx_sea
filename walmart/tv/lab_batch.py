"""Run Walmart TV collection in primary and deferred recovery phases."""
import json
import os
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

from walmart.tv.lab_listing import ListingPass
from walmart.tv.wmart_tv_main import WalmartTVMainCrawler
from walmart.tv.wmart_tv_bsr import WalmartTVBSRCrawler
from walmart.tv.wmart_tv_dt import WalmartTVDetailCrawler


def write_status(path, status):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                     delete=False, suffix='.tmp') as stream:
        temporary = stream.name
        json.dump(status, stream, ensure_ascii=False, indent=2, default=str)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def pending_details(connection, batch_id):
    cursor = connection.cursor()
    try:
        cursor.execute('''SELECT count(*) FROM wmart_tv_product_list pl
                          WHERE pl.account_name = %s AND pl.batch_id = %s
                          AND pl.product_url IS NOT NULL AND NOT EXISTS (
                            SELECT 1 FROM tv_retail_com rc WHERE rc.account_name = pl.account_name
                            AND rc.batch_id = pl.batch_id AND rc.product_url = pl.product_url)''',
                       ('Walmart', batch_id))
        return cursor.fetchone()[0]
    finally:
        cursor.close()


def listing_zips(listing_passes):
    observed = {}
    for kind in ('main', 'bsr'):
        listing = listing_passes.get(kind)
        if listing is None:
            continue
        for page in listing.pages.values():
            if page.get('status') != 'ok':
                continue
            for row in page.get('records') or []:
                if row.get('product_url'):
                    observed.setdefault(row['product_url'], page.get('zip'))
    return observed



def listing_complete(listing):
    target = listing.crawler.max_products
    end = listing.confirmed_end
    if any(result.get('status') != 'ok' for page, result in listing.pages.items()
           if not isinstance(end, int) or page <= end):
        return False
    reached_end = (isinstance(end, int) and end > 0 and
                   all(page in listing.applied and listing.pages.get(page, {}).get('status') == 'ok'
                       for page in range(1, end + 1)))
    return listing.saved_total >= target or reached_end


def details_reconciled(detail_runs, recovered_urls):
    if not detail_runs:
        return False
    allowed_errors = {'detail_zenrows_recovery_exhausted', 'detail_save_rejected'}
    for entry in detail_runs:
        if entry.get('ok'):
            continue
        report = entry.get('report') or {}
        if not report.get('all_targets_processed'):
            return False
        errors = report.get('run_errors') or []
        if any(error.get('stage') not in allowed_errors or not error.get('url') for error in errors):
            return False
        pending = {error['url'] for error in errors}
        pending.update(item.get('url') for item in report.get('lab_partial_unresolved') or [])
        if None in pending or not pending or not pending <= recovered_urls:
            return False
        missing = report.get('target_records', 0) - report.get('detail_records', 0)
        if missing > len(pending):
            return False
    return True

def run_lab_batch(integrated):
    started = time.monotonic()
    transport = integrated._lab_transport
    root = Path(integrated._lab_output_directory)
    root.mkdir(parents=True, exist_ok=True)
    previous = getattr(integrated, '_lab_previous_status', None) or {}
    status = dict(previous)
    if previous.get('errors'):
        status['error_history'] = list(previous.get('error_history') or []) + [previous['errors']]
    status.update({'batch_id': integrated.batch_id, 'route': transport.route,
              'smoke': bool(getattr(integrated, '_lab_smoke', False)),
              'chain': bool(getattr(integrated, '_lab_chain', False)),
              'runtime': getattr(integrated, '_lab_runtime', {}),
              'state': 'running', 'stages': dict(previous.get('stages') or {}), 'errors': []})
    status.pop('transport_request_counts', None)
    write_status(root / 'status.json', status)
    listing_passes = {}
    crawlers = {}
    detail_runs = list(previous.get('detail_runs') or [])
    zenrows_only = bool(getattr(integrated, '_lab_zenrows_only', False))
    log_file = integrated.base_crawler.start_logging(integrated.batch_id)
    print(f'[BATCH] batch={integrated.batch_id} route={transport.route}', flush=True)
    try:
        for kind, cls in (('main', WalmartTVMainCrawler), ('bsr', WalmartTVBSRCrawler)):
            listing = cls(test_mode=False, batch_id=integrated.batch_id)
            listing._lab_transport = transport
            if getattr(integrated, '_lab_smoke', False):
                listing.max_products = 1
            crawlers[kind] = listing
            try:
                if not listing.initialize():
                    raise RuntimeError('listing initialization failed')
                listing_passes[kind] = ListingPass(listing, root / (kind + '_listing.json'))
                if not zenrows_only:
                    listing_passes[kind].collect_primary()
            except Exception as exc:
                status['errors'].append({'stage': kind + '_primary', 'error': type(exc).__name__})
                print(f'[LAB ERROR] stage={kind}_primary error={type(exc).__name__}', flush=True)
        for kind in (() if zenrows_only else ('main', 'bsr')):
            listing_pass = listing_passes.get(kind)
            if listing_pass is None:
                continue
            try:
                if kind == 'bsr':
                    listing_pass.crawler.db_item_map = listing_pass.crawler.build_db_item_cache('wmart_tv_product_list')
                listing_pass.apply_contiguous()
            except Exception as exc:
                status['errors'].append({'stage': kind + '_save', 'error': type(exc).__name__})
        probe = next((crawler.db_conn for crawler in crawlers.values() if crawler.db_conn), None)
        replayed_details = set()
        if probe is not None and previous:
            try:
                from walmart.tv.wmart_tv_replay_saves import replay_batch
                recovery_dir = root / 'save_recovery'
                pending = list(recovery_dir.glob('*.pending.json'))
                snapshots = {}
                for path in pending:
                    try:
                        payload = json.loads(path.read_text(encoding='utf-8'))
                        if (payload.get('batch_id') == integrated.batch_id
                                and payload.get('account_name') == 'Walmart'
                                and payload.get('kind') == 'insert_detail'):
                            snapshots[path] = (payload.get('product') or {}).get('product_url')
                    except (OSError, ValueError):
                        continue
                if pending:
                    if not replay_batch(integrated.batch_id, directory=recovery_dir):
                        status['errors'].append({'stage': 'db_save_replay', 'error': 'unresolved'})
                    replayed_details = {url for path, url in snapshots.items() if url and not path.exists()}
                    status['resolved_detail_urls'] = sorted(set(previous.get('resolved_detail_urls') or []) | replayed_details)
                    write_status(root / 'status.json', status)
            except Exception as exc:
                status['errors'].append({'stage': 'db_save_replay', 'error': type(exc).__name__})
        # A saved row created in this pass has already had its backup attempt.
        saved_before = set()
        if probe is not None and previous:
            cursor = probe.cursor()
            try:
                cursor.execute('SELECT product_url FROM tv_retail_com WHERE account_name = %s AND batch_id = %s',
                               ('Walmart', integrated.batch_id))
                saved_before = {row[0] for row in cursor.fetchall()}
            finally:
                cursor.close()
        staged = {}
        if probe is not None and not zenrows_only:
            try:
                from walmart.tv.lab_staged_details import collect_staged, unranked_candidates
                candidates = unranked_candidates(listing_passes, probe, integrated.batch_id)
                print(f'[LAB UNRANKED PRIMARY] items={len(candidates)}', flush=True)
                staged = collect_staged(integrated, candidates, root, write_state=write_status,
                                        listing_context=listing_zips(listing_passes))
            except Exception as exc:
                status['errors'].append({'stage': 'unranked_primary', 'error': type(exc).__name__})

        def run_details(label):
            if probe is None or not pending_details(probe, integrated.batch_id):
                return
            detail = WalmartTVDetailCrawler(batch_id=integrated.batch_id, test_mode=False)
            detail._lab_transport = transport
            detail._lab_staged_details = staged
            detail._lab_listing_zips = listing_zips(listing_passes)
            detail._lab_zenrows_only = zenrows_only
            detail.detail_next_data_workers = 1
            detail.zenrows_recovery_workers = 1
            detail.save_recovery_dir = root / 'save_recovery'
            try:
                ok = detail.run()
                detail_runs.append({'stage': label, 'ok': bool(ok), 'report': detail.detail_report})
                status['detail_runs'] = detail_runs
                write_status(root / 'status.json', status)
            except Exception as exc:
                status['errors'].append({'stage': label, 'error': type(exc).__name__})

        run_details('primary_details')
        for kind in (() if zenrows_only else ('main', 'bsr')):
            listing_pass = listing_passes.get(kind)
            if listing_pass is None:
                continue
            try:
                listing_pass.recover_missing()
                if kind == 'bsr':
                    listing_pass.crawler.db_item_map = listing_pass.crawler.build_db_item_cache('wmart_tv_product_list')
                listing_pass.apply_contiguous()
            except Exception as exc:
                status['errors'].append({'stage': kind + '_recovery', 'error': type(exc).__name__})
        run_details('newly_recovered_list_details')
        if probe is not None and getattr(integrated, '_lab_previous_status', None):
            try:
                from walmart.tv.lab_saved_full import recover_saved_full
                status['saved_full_recovery'] = recover_saved_full(integrated, probe, root, listing_zips(listing_passes), only_urls=saved_before)
            except Exception as exc:
                status['errors'].append({'stage': 'saved_full_recovery', 'error': type(exc).__name__})
        if probe is not None and previous:
            try:
                from walmart.tv.lab_saved_partial import recover_saved_partials
                status['saved_partial_recovery'] = recover_saved_partials(integrated, probe, root, only_urls=saved_before)
            except Exception as exc:
                status['errors'].append({'stage': 'saved_partial_recovery', 'error': type(exc).__name__})

        for kind, listing_pass in listing_passes.items():
            target = listing_pass.crawler.max_products
            end = listing_pass.confirmed_end
            failed = [page for page, result in listing_pass.pages.items() if result['status'] != 'ok'
                      and (not isinstance(end, int) or page <= end)]
            beyond_end = [page for page, result in listing_pass.pages.items() if result['status'] != 'ok'
                          and isinstance(end, int) and page > end]
            recovered_pages = {page: result for page, result in listing_pass.pages.items()
                               if result.get('status') == 'ok' and result.get('previous_failure')}
            status['stages'][kind] = {'saved': listing_pass.saved_total, 'target': target,
                                      'failed_pages': failed, 'beyond_confirmed_end_pages': beyond_end,
                                      'confirmed_end': listing_pass.confirmed_end,
                                      'recovered_pages': sorted(recovered_pages),
                                      'location_unverified_pages': sorted(page for page, result in recovered_pages.items()
                                                                          if not result.get('location_verified')),
                                      'boundary_session_unverified_pages': sorted(recovered_pages)}
        status['pending_details'] = pending_details(probe, integrated.batch_id) if probe else None
        for kind, stage in status['stages'].items():
            if stage['location_unverified_pages'] or stage['boundary_session_unverified_pages']:
                print(f'[LIST RECOVERY WARNING] {kind}: location/session not fully verified; see {root / "status.json"}', flush=True)
        status['detail_runs'] = detail_runs
        status['unranked_staged_remaining'] = len(staged)
        recovered = set(previous.get('resolved_detail_urls') or []) | replayed_details
        for result in status.get('saved_full_recovery', []) + status.get('saved_partial_recovery', []):
            if result.get('status') == 'recovered' and result.get('url'):
                recovered.add(result['url'])
        status['resolved_detail_urls'] = sorted(recovered)
        pending_snapshots = list((root / 'save_recovery').rglob('*.pending.json'))
        status['pending_recovery_snapshots'] = len(pending_snapshots)
        status['pending_counts_unverified'] = False
        recovery_results = status.get('saved_full_recovery', []) + status.get('saved_partial_recovery', [])
        recovery_ok = all(entry.get('status') == 'recovered' or
                          (entry.get('status') == 'unresolved' and entry.get('url') in recovered)
                          for entry in recovery_results)
        complete_lists = len(listing_passes) == 2 and all(
            listing_complete(entry) for entry in listing_passes.values())
        location_or_boundary_unverified = any(
            stage.get('location_unverified_pages') or stage.get('boundary_session_unverified_pages')
            for stage in status['stages'].values())
        status['state'] = ('complete' if complete_lists and not status['errors']
                           and not location_or_boundary_unverified
                           and status['pending_details'] == 0 and not pending_snapshots
                           and recovery_ok and details_reconciled(detail_runs, recovered)
                           else 'partial')
        return status['state'] == 'complete'
    except KeyboardInterrupt:
        status['state'] = 'interrupted'
        status['pending_counts_unverified'] = True
        raise
    except Exception as exc:
        status['state'] = 'failed'
        status['errors'].append({'stage': 'batch', 'error': type(exc).__name__})
        print(f'[LAB ERROR] stage=batch error={type(exc).__name__}', flush=True)
        return False
    finally:
        cleanup_error = None
        counts = getattr(transport, 'request_counts', None)
        if not isinstance(counts, Mapping):
            counts = {}
        status['transport_request_counts'] = {
            key: counts.get(key, 0) for key in ('verification_detected', 'verification_cleared',
                                               'verification_failed', 'product_request_attempt_failed')}
        print(f"[WALMART REQUEST COUNTS] {json.dumps(status['transport_request_counts'])}", flush=True)
        for listing in crawlers.values():
            try:
                if listing.db_conn and not listing.db_conn.closed:
                    listing.db_conn.close()
            except Exception as exc:
                cleanup_error = cleanup_error or exc
                status['state'] = 'failed'
                status['errors'].append({'stage': 'database_close', 'error': type(exc).__name__})
        try:
            write_status(root / 'status.json', status)
        except Exception as exc:
            cleanup_error = cleanup_error or exc
            status['state'] = 'failed'
            status['errors'].append({'stage': 'status_save', 'error': type(exc).__name__})
        print(f"[LAB BATCH END] state={status['state']} output={root} log={log_file}", flush=True)
        try:
            from walmart.tv.wmart_tv_crawl import send_walmart_tv_email_report
            severity = ('ok' if status['state'] == 'complete' else
                        'warning' if status['state'] == 'partial' else 'sos')
            body = (f"product: TV\nbatch: {integrated.batch_id}\nstate: {status['state']}\n"
                    f"MAIN saved: {(status['stages'].get('main') or {}).get('saved', 'unverified')}\n"
                    f"BSR saved: {(status['stages'].get('bsr') or {}).get('saved', 'unverified')}\n"
                    f"pending details: {status.get('pending_details', 'unverified')}\n"
                    f"pending recovery snapshots: {status.get('pending_recovery_snapshots', 'unverified')}\n"
                    f"elapsed seconds: {time.monotonic() - started:.0f}\n"
                    f"status: {root / 'status.json'}\nlog: {log_file}\n")
            if status.get('pending_counts_unverified'):
                body += 'Pending counts may be from an earlier checkpoint.\n'
            if status.get('errors'):
                body += '\nCurrent batch errors:\n' + '\n'.join(
                    f"- {entry.get('stage')}: {entry.get('error')}" for entry in status['errors'][:20]) + '\n'
            for entry in detail_runs:
                report = entry.get('report') or {}
                issues = [(label, item) for label, key in (
                    ('error', 'run_errors'), ('review mismatch', 'review_mismatches'),
                    ('redirect', 'redirects')) for item in report.get(key) or []]
                if issues:
                    body += f"\nDetail run {entry.get('stage')} (historical observations):\n"
                    body += '\n'.join(f"- {label}: {item.get('stage', '')} {item.get('url', '')} "
                                      f"{item.get('message', '')}" for label, item in issues[:20]) + '\n'
            subject = '[USA] WMART TV crawling report'
            if severity == 'sos':
                subject = 'SOS ' + subject
            elif severity == 'warning':
                subject = 'WARNING ' + subject
            send_walmart_tv_email_report(subject, body)
        except Exception as exc:
            print(f'[EMAIL ERROR] error={type(exc).__name__}', flush=True)
        integrated._telegram_status = dict(status)
        integrated._telegram_log = log_file
        integrated.base_crawler.stop_logging()
        if cleanup_error is not None:
            raise cleanup_error
