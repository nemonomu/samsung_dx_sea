"""Isolated Scrapling StealthySession RPC worker; stdin/stdout are private pipes."""

import json
import sys

RPC_PREFIX = "BESTBUY_SCRAPLING_RPC="


def emit(payload):
    sys.stdout.write(RPC_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def start_session(request, *, session_cls=None):
    if session_cls is None:
        from scrapling.fetchers import StealthySession
        session_cls = StealthySession

    headless = bool(request.get("headless", False))
    user_data_dir = str(request.get("user_data_dir") or "")
    real_chrome = bool(request.get("real_chrome", True))
    disable_http2 = bool(request.get("disable_http2", False))
    timeout_ms = max(1000, int(request.get("timeout_ms") or 60000))

    base_kwargs = {
        "headless": headless,
        "user_data_dir": user_data_dir,
        "timeout": timeout_ms,
        "hide_canvas": True,
        "block_webrtc": True,
        "allow_webgl": True,
    }
    if disable_http2:
        base_kwargs["extra_flags"] = ["--disable-http2"]

    attempts = [real_chrome]
    if real_chrome:
        attempts.append(False)

    last_exc = None
    for use_real_chrome in attempts:
        session = session_cls(real_chrome=use_real_chrome, **base_kwargs)
        try:
            session.start()
            pages = getattr(session.context, "pages", None) or []
            page = pages[0] if pages else session.context.new_page()
            try:
                browser_version = str(page.evaluate("() => navigator.userAgent") or "scrapling_stealthy")
            except Exception:
                browser_version = "scrapling_stealthy"
            return session, page, {
                "ok": True,
                "url": str(getattr(page, "url", "") or ""),
                "browser_version": browser_version,
            }
        except Exception as exc:
            last_exc = exc
            try:
                session.close()
            except Exception:
                pass
    raise last_exc


def wrap_js_body(js, timeout_ms):
    return (
        "() => Promise.race([\n"
        "  Promise.resolve().then(() => {\n"
        f"{js}\n"
        "  }),\n"
        f"  new Promise((_, reject) => setTimeout(() => reject(new Error('scrapling_js_timeout')), {int(timeout_ms)}))\n"
        "])"
    )


def handle_command(state, request, *, session_cls=None):
    cmd = str(request.get("cmd") or "").strip()
    if cmd == "start":
        session, page, info = start_session(request, session_cls=session_cls)
        state["session"] = session
        state["page"] = page
        return info, False
    if cmd == "get":
        page = state.get("page")
        if page is None:
            raise RuntimeError("Scrapling session is not started")
        url = str(request.get("url") or "")
        timeout_ms = max(1000, int(request.get("timeout_ms") or 60000))
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        return {
            "ok": True,
            "url": str(getattr(page, "url", "") or ""),
            "status": getattr(resp, "status", None) if resp is not None else None,
        }, False
    if cmd == "run_js":
        page = state.get("page")
        if page is None:
            raise RuntimeError("Scrapling session is not started")
        js = str(request.get("js") or "")
        timeout_ms = max(1000, int(request.get("timeout_ms") or 120000))
        result = page.evaluate(wrap_js_body(js, timeout_ms))
        return {
            "ok": True,
            "result": result,
            "url": str(getattr(page, "url", "") or ""),
        }, False
    if cmd == "close":
        session = state.pop("session", None)
        state.pop("page", None)
        if session is not None:
            session.close()
        return {"ok": True}, True
    raise ValueError(f"Unknown Scrapling RPC command: {cmd!r}")


def main():
    state = {}
    exit_code = 0
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            cmd = ""
            try:
                request = json.loads(line)
                cmd = str(request.get("cmd") or "").strip()
                response, should_exit = handle_command(state, request)
                emit(response)
                if should_exit:
                    break
            except Exception as exc:
                emit({
                    "ok": False,
                    "error": str(exc),
                    "exception_type": type(exc).__name__,
                })
                if cmd == "start":
                    exit_code = 1
                    break
    finally:
        session = state.pop("session", None)
        state.pop("page", None)
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
