"""Walmart TV batch launcher with resumable deferred recovery."""
import argparse
import json
import importlib.metadata
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import gettempdir

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from walmart.tv.wmart_tv_crawl import WalmartTVIntegratedCrawler, batch_lock
except Exception as import_error:
    try:
        from walmart.tv.walmart_tv_telegram import send
        print(f"[TELEGRAM] {send({'state': 'failed', 'errors': [{'stage': 'import', 'error': type(import_error).__name__}]})}", flush=True)
    except Exception:
        pass
    raise

STATE_ROOT = ROOT / 'recovery' / 'walmart_tv_batches'


def runtime_info():
    from walmart.tv import lab_transport
    versions = {}
    for name in ('scrapling', 'curl_cffi'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = 'unavailable'
    selenium = os.environ.get('WALMART_SELENIUMBASE_PYTHON') or str(
        Path(__file__).parent / 'seleniumbase-venv' / 'Scripts' / 'python.exe')
    try:
        completed = subprocess.run([selenium, '-c',
                                    'import importlib.metadata;print(importlib.metadata.version("seleniumbase"))'],
                                   capture_output=True, text=True, timeout=10,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
        versions['seleniumbase'] = completed.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        versions['seleniumbase'] = 'unavailable'
    return {'python': '.'.join(map(str, sys.version_info[:3])), 'versions': versions,
            'route_order': ['scrapling', 'curl_cffi_chrome', 'seleniumbase_chrome',
                            'zenrows_static', 'zenrows_js'],
            'request_spacing_seconds': lab_transport.REQUEST_SPACING}


def _read_status(batch_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', batch_id or ''):
        raise ValueError('invalid batch ID')
    path = STATE_ROOT / batch_id / 'status.json'
    status = json.loads(path.read_text(encoding='utf-8'))
    if status.get('batch_id') != batch_id:
        raise ValueError('batch checkpoint mismatch')
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description='Walmart US TV collection and recovery')
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument('--resume')
    resume.add_argument('--resume-latest', action='store_true')
    parser.add_argument('--zenrows-recovery', action='store_true')
    args = parser.parse_args(argv)
    if args.zenrows_recovery and not (args.resume or args.resume_latest):
        parser.error('ZenRows recovery requires a batch to resume')

    context = {}
    try:
        return _run(args, context)
    except BaseException as exc:
        crawler = context.get('crawler')
        if not (crawler and getattr(crawler, '_telegram_attempted', False) is True):
            try:
                state = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
                previous_status = getattr(crawler, '_telegram_status', None) if crawler else None
                status = dict(previous_status) if isinstance(previous_status, dict) else {}
                status.update(state=state, batch_id=getattr(crawler, 'batch_id', None) or args.resume)
                status['errors'] = list(status.get('errors') or []) + [
                    {'stage': 'launcher', 'error': type(exc).__name__}]
                _notify(crawler, status, getattr(crawler, '_telegram_log', None) if crawler else None)
            except Exception as notification_error:
                print(f'[TELEGRAM ERROR] error={type(notification_error).__name__}', flush=True)
        raise


def _run(args, context):

    with batch_lock(Path(gettempdir()) / 'samsung-dx-sea-walmart-tv.lock') as acquired:
        if not acquired:
            print('[BATCH SKIP] already running', flush=True)
            return 75
        previous = None
        if args.resume_latest:
            candidates = []
            for path in STATE_ROOT.glob('*/status.json'):
                try:
                    status = _read_status(path.parent.name)
                    candidates.append((path.stat().st_mtime_ns, path.parent.name, status))
                except (OSError, ValueError):
                    continue
            if not candidates:
                raise ValueError('no resumable Walmart TV batch')
            _, args.resume, previous = max(candidates)
        elif args.resume:
            previous = _read_status(args.resume)

        crawler = WalmartTVIntegratedCrawler(batch_id=args.resume)
        context['crawler'] = crawler
        if not crawler.batch_id:
            crawler.batch_id = crawler.base_crawler.generate_batch_id(crawler.account_name)
            if (STATE_ROOT / crawler.batch_id).exists():
                raise FileExistsError('batch checkpoint already exists')
        output = STATE_ROOT / crawler.batch_id
        output.mkdir(parents=True, exist_ok=True)
        from walmart.tv.lab_chain import ChainedTransport
        from walmart.tv.lab_batch import run_lab_batch
        from walmart.tv.seleniumbase_adapter import has_visible_desktop
        transport = ChainedTransport(backup_only=args.zenrows_recovery)
        transport.manual_verification = not args.zenrows_recovery and has_visible_desktop()
        transport.event_path = output / 'transport_events.jsonl'
        transport.evidence_dir = output / 'evidence'
        crawler._lab_transport = transport
        crawler._lab_output_directory = output
        crawler._lab_chain = True
        crawler._lab_runtime = runtime_info()
        crawler._lab_runtime['browser_session'] = (
            'seleniumbase_headed' if transport.manual_verification else 'seleniumbase_headless')
        crawler._lab_previous_status = previous
        crawler._lab_zenrows_only = args.zenrows_recovery
        try:
            success = run_lab_batch(crawler)
        finally:
            transport.close()
        status = getattr(crawler, '_telegram_status', None)
        if isinstance(status, dict):
            _notify(crawler, status, getattr(crawler, '_telegram_log', None))
        return 0 if success else 1


def _notify(crawler, status, log_file=None):
    if crawler is not None:
        crawler._telegram_attempted = True
    try:
        from walmart.tv.walmart_tv_telegram import send
        result = f'[TELEGRAM] {send(status, log_file)}'
    except Exception as exc:
        result = f'[TELEGRAM ERROR] error={type(exc).__name__}'
    print(result, flush=True)
    if isinstance(log_file, (str, Path)) and log_file:
        try:
            with open(log_file, 'a', encoding='utf-8') as stream:
                stream.write(result + '\n')
        except (OSError, ValueError, TypeError):
            print('[TELEGRAM] log write failed', flush=True)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
