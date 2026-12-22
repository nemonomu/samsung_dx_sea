"""Isolated SeleniumBase UC + CDP worker. No retailer-specific navigation."""
import contextlib,json,sys,tempfile
from seleniumbase import SB
import seleniumbase_isolation as isolation
from seleniumbase_isolation import install_probe_guard,free_debug_port,verify_debug_owner
from verification_page import is_verification_page
output=sys.stdout

def emit(value):
    output.write(json.dumps(value,ensure_ascii=True)+'\n');output.flush()

manager=None;profile=None
try:
    install_probe_guard()
    port=free_debug_port()
    profile=tempfile.TemporaryDirectory(prefix='seleniumbase-lab-')
    with contextlib.redirect_stdout(sys.stderr):
        headed = '--headed' in sys.argv[1:]
        manager=SB(uc=True,test=True,ad_block=True,headless=not headed,headed=headed,locale_code='es-MX',
                   chromium_arg='--remote-debugging-port='+str(port),user_data_dir=profile.name)
        sb=manager.__enter__()
        verify_debug_owner(port)
    emit({'status':'ready','debug_port':port,'blocked_probes':isolation.blocked_probes})
except BaseException as exc:
    if manager is not None:
        with contextlib.suppress(Exception),contextlib.redirect_stdout(sys.stderr):manager.__exit__(None,None,None)
    if profile is not None:
        with contextlib.suppress(Exception):profile.cleanup()
    emit({'status':'startup_error','error':str(exc)[:1000]})
    sys.exit(1)

activated=False
try:
    for line in sys.stdin:
        try:
            item=json.loads(line)
            if item.get('op')=='close':break
            if item.get('op') not in ('fetch','snapshot','verification_screenshot'):
                raise ValueError('unsupported command')
            if item['op']=='verification_screenshot':
                error = None
                try:
                    with contextlib.redirect_stdout(sys.stderr):
                        current = sb.cdp.get_current_url() if activated else None
                        if current != item['url'] or not is_verification_page(
                                sb.cdp.get_page_source(include_shadow_dom=False), current):
                            error = 'verification_page_changed'
                        else:
                            sb.cdp.save_screenshot(item['path'])
                except Exception as exc:
                    error = type(exc).__name__
                emit({'status':'ok','result':[error]})
                continue
            with contextlib.redirect_stdout(sys.stderr):
                if item['op']=='fetch':
                    if not activated:
                        sb.activate_cdp_mode(item['url']);activated=True
                    else:sb.cdp.open(item['url'])
                    sb.sleep(3)
                elif not activated:
                    raise ValueError('no active page')
                final=sb.cdp.get_current_url();raw=sb.cdp.get_page_source(include_shadow_dom=False)
            emit({'status':'ok','result':[None,final,raw]})
        except Exception as exc:
            emit({'status':'error','error':str(exc)[:1000]})
finally:
    try:
        with contextlib.redirect_stdout(sys.stderr):manager.__exit__(None,None,None)
    finally:profile.cleanup()

