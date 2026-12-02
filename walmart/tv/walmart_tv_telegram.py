"""Send a bounded Walmart TV batch summary without changing its outcome."""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from common.sea_telegram import send as send_local

ROOT = Path(__file__).resolve().parent


def message(status, log_file=None):
    labels = {'complete': ('🟢', '완료'), 'partial': ('🟠', '부분 수집'),
              'failed': ('🔴', '실행 오류'), 'interrupted': ('⚪', '사용자 중단')}
    state = status.get('state') or 'failed'
    icon, label = labels.get(state, ('⚪', '상태 미확인'))
    lines = [f"{icon} [미국 Walmart TV] {label}", "",
             f"• 배치: {status.get('batch_id') or '미확인'}"]
    if status.get('collect_only'):
        mode = '실접속 표본' if status.get('smoke') else '실수집'
        lines.append(f'• {mode}, 로컬 파일 저장 · 운영 DB 적재 없음')
    for kind, title in (('main', 'MAIN'), ('bsr', 'BSR')):
        stage = (status.get('stages') or {}).get(kind) or {}
        lines.append(f"• {title}: {stage.get('saved', '미확인')} / {stage.get('target', '미확인')}")
    if status.get('collect_only'):
        lines.append(f"• 상세: {status.get('saved_details', '미확인')} / {status.get('target_details', '미확인')}")
        lines.append(f"• 상세 내 미확인 항목이 있는 상품: {status.get('partial_details', '미확인')}")
    else:
        lines.append(f"• 상세 미저장: {status.get('pending_details', '미확인')}")
        lines.append(f"• 미완료 복구 파일: {status.get('pending_recovery_snapshots', '미확인')}")
    if status.get('pending_counts_unverified'):
        lines.append('미완료 건수는 이전 기록일 수 있습니다.')
    if state != 'complete':
        issues = []
        for error in status.get('errors') or []:
            issues.append(f"{error.get('stage', '수집')}: {error.get('error', '미확인')}")
        for run in status.get('detail_runs') or []:
            for error in (run.get('report') or {}).get('run_errors') or []:
                path = urlparse(str(error.get('url') or '')).path
                item = re.search(r'/(\d+)(?:/|$)', path)
                issues.append(f"상세 {error.get('stage', '오류')}" + (f" (상품 {item.group(1)})" if item else ''))
        if issues:
            lines.extend(('', '최근 오류 기록 (이전에 복구된 시도 포함 가능)'))
            lines.extend('• ' + issue[:200] for issue in issues[-3:])
        for kind, stage in (status.get('stages') or {}).items():
            if stage.get('failed_pages'):
                lines.append(f"{kind.upper()} 미확인 페이지: {stage['failed_pages']}")
            if stage.get('location_unverified_pages') or stage.get('boundary_session_unverified_pages'):
                lines.append(f'{kind.upper()} 복구 목록의 배송지 또는 순위 경계 미확인')
    if log_file:
        lines.extend(('', f'📄 로그: {log_file}'))
    return '\n'.join(lines)[:3500]


def send(status, log_file=None):
    batch_id = status.get('batch_id')
    if isinstance(batch_id, str) and (batch_id == 'w_test' or batch_id.startswith('t_w_')):
        return '테스트 배치 발송 생략'
    result = send_local(ROOT, message(status, log_file))
    if result != '미설정':
        return result
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        return '미설정'
    base = Path(local)
    if not any((base / name / 'telegram.xml').is_file() for name in ('WalmartUSTV', 'CarrefourTV')):
        return '미설정'
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                 str(ROOT / 'walmart_telegram_setup.ps1'), '-Read'],
                                capture_output=True, text=True, encoding='utf-8', timeout=15, check=True,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        config = json.loads(result.stdout)
        payload = urlencode({'chat_id': config['chat_id'], 'text': message(status, log_file)}).encode('utf-8')
        request = Request('https://api.telegram.org/bot' + config['token'] + '/sendMessage', data=payload)
        with urlopen(request, timeout=15) as response:
            if not json.load(response).get('ok'):
                raise ValueError('Telegram rejected message')
        return '발송 성공'
    except HTTPError as exc:
        return f'발송 실패 (Telegram HTTP {exc.code})'
    except Exception:
        return '발송 실패 (설정 또는 네트워크 확인)'
