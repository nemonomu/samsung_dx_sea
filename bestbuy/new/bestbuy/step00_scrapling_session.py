"""Scrapling StealthySession browser proxy duck-typing DrissionPage's ChromiumPage."""

from collections import deque
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

DEFAULT_SCRAPLING_BACKUP_CATEGORIES = {"REF"}
RPC_PREFIX = "BESTBUY_SCRAPLING_RPC="
_TRUE_VALUES = {"1", "true", "yes", "on", "y"}
_FALSE_VALUES = {"0", "false", "no", "off", "n"}


def _env_lookup(env, name, default=""):
    source = os.environ if env is None else env
    value = source.get(name)
    return default if value is None else str(value)


def _env_flag(env, name, default=False):
    raw = _env_lookup(env, name, "").strip().lower()
    if raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    return bool(default)


def browser_backend(env=None):
    value = _env_lookup(env, "BESTBUY_BROWSER_BACKEND", "drissionpage").strip().lower()
    return value or "drissionpage"


def is_scrapling_backend(env=None):
    return browser_backend(env) == "scrapling"


def scrapling_backup_enabled(env=None):
    raw = _env_lookup(env, "BESTBUY_SCRAPLING_BACKUP", "").strip().lower()
    if raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    category = _env_lookup(env, "BESTBUY_CATEGORY", "").strip().upper()
    return category in DEFAULT_SCRAPLING_BACKUP_CATEGORIES


def resolve_scrapling_python(env=None):
    configured = _env_lookup(env, "BESTBUY_SCRAPLING_PYTHON", "").strip()
    if configured:
        return configured
    venv_python = Path(__file__).resolve().parent.parent / ".scrapling-venv" / "Scripts" / "python.exe"
    if venv_python.exists():
        return str(venv_python)
    return sys.executable


class ScraplingBrowserPage:
    """Subprocess-backed browser page compatible with DrissionPage's get/run_js/quit."""

    def __init__(
        self,
        *,
        user_data_dir,
        headless=False,
        executable="",
        worker_path=None,
        real_chrome=True,
        disable_http2=False,
        start_timeout=60,
    ):
        self.user_data_dir = str(user_data_dir)
        self.headless = bool(headless)
        self.executable = str(executable or resolve_scrapling_python())
        self.worker_path = Path(worker_path) if worker_path else Path(__file__).with_name("step00_scrapling_worker.py")
        self.real_chrome = bool(real_chrome)
        self.disable_http2 = bool(disable_http2)
        self.url = ""
        self.browser_version = "scrapling_stealthy"
        self._closed = False
        self._lock = threading.Lock()
        self._responses = queue.Queue()
        self._stderr_lines = deque(maxlen=40)

        popen_kwargs = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        self._proc = subprocess.Popen([self.executable, "-I", str(self.worker_path)], **popen_kwargs)
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

        try:
            reply = self._rpc(
                {
                    "cmd": "start",
                    "headless": self.headless,
                    "user_data_dir": self.user_data_dir,
                    "real_chrome": self.real_chrome,
                    "disable_http2": self.disable_http2,
                    "timeout_ms": max(1000, int(start_timeout * 1000)),
                },
                timeout=start_timeout + 15,
            )
            self.url = str(reply.get("url") or "")
            self.browser_version = str(reply.get("browser_version") or "scrapling_stealthy")
        except Exception:
            self._force_kill()
            raise

    def _read_stdout(self):
        stream = self._proc.stdout
        if stream is None:
            return
        try:
            for line in stream:
                if line.startswith(RPC_PREFIX):
                    payload = line[len(RPC_PREFIX):].strip()
                    try:
                        self._responses.put(("msg", json.loads(payload)))
                    except ValueError as exc:
                        self._responses.put(("eof", f"invalid_rpc_json: {exc}"))
        finally:
            self._responses.put(("eof", "worker_stdout_closed"))

    def _read_stderr(self):
        stream = self._proc.stderr
        if stream is None:
            return
        for line in stream:
            text = line.rstrip("\r\n")
            if text:
                self._stderr_lines.append(text)

    def _stderr_tail(self):
        return " | ".join(self._stderr_lines)

    def _force_kill(self):
        self._closed = True
        proc = getattr(self, "_proc", None)
        if proc is None:
            return
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass

    def _rpc(self, payload, timeout):
        with self._lock:
            if self._closed:
                raise RuntimeError("Scrapling browser session is closed")
            if self._proc.poll() is not None:
                tail = self._stderr_tail()
                raise RuntimeError(
                    f"Scrapling worker exited unexpectedly (code={self._proc.returncode})"
                    + (f": {tail}" if tail else "")
                )
            try:
                self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            except OSError as exc:
                self._force_kill()
                tail = self._stderr_tail()
                raise RuntimeError(f"Scrapling worker pipe write failed: {exc}" + (f" ({tail})" if tail else "")) from exc

            try:
                kind, data = self._responses.get(timeout=timeout)
            except queue.Empty as exc:
                self._force_kill()
                tail = self._stderr_tail()
                raise TimeoutError(
                    f"Scrapling worker timed out after {timeout}s for cmd={payload.get('cmd')}"
                    + (f": {tail}" if tail else "")
                ) from exc

            if kind == "eof":
                self._force_kill()
                tail = self._stderr_tail()
                raise RuntimeError(
                    f"Scrapling worker disconnected ({data})"
                    + (f": {tail}" if tail else "")
                )
            if not isinstance(data, dict):
                raise RuntimeError(f"Scrapling worker returned invalid RPC payload: {type(data).__name__}")
            if not data.get("ok"):
                err = str(data.get("error") or "Scrapling RPC error")
                exc_type = str(data.get("exception_type") or "")
                if "timeout" in err.lower() or "Timeout" in exc_type:
                    raise TimeoutError(err)
                raise RuntimeError(f"{exc_type}: {err}" if exc_type else err)
            return data

    def get(self, url, timeout=60):
        timeout_sec = max(1, int(timeout or 60))
        reply = self._rpc(
            {"cmd": "get", "url": str(url), "timeout_ms": timeout_sec * 1000},
            timeout=timeout_sec + 15,
        )
        self.url = str(reply.get("url") or url)
        return True

    def run_js(self, js, timeout=120):
        timeout_sec = max(1, int(timeout or 120))
        reply = self._rpc(
            {"cmd": "run_js", "js": str(js), "timeout_ms": timeout_sec * 1000},
            timeout=timeout_sec + 15,
        )
        if reply.get("url"):
            self.url = str(reply["url"])
        return reply.get("result")

    def close(self):
        if self._closed:
            return
        try:
            if self._proc.poll() is None:
                try:
                    self._rpc({"cmd": "close"}, timeout=5)
                except Exception:
                    pass
        finally:
            self._force_kill()

    def quit(self):
        self.close()


def create_scrapling_browser_page(
    *,
    run_root,
    name,
    headless=False,
    local_port=0,
    profile_name="",
    port_seed="",
):
    del local_port, port_seed
    run_root = Path(run_root)
    profile_key = str(profile_name or name)
    profile_dir = run_root / "raw" / f"{profile_key}_scrapling_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    page = ScraplingBrowserPage(
        user_data_dir=str(profile_dir),
        headless=bool(headless),
        real_chrome=_env_flag(None, "BESTBUY_SCRAPLING_REAL_CHROME", default=True),
        disable_http2=_env_flag(None, "BESTBUY_SCRAPLING_DISABLE_HTTP2", default=False),
    )
    return page, {
        "browser_name": str(name),
        "browser_backend": "scrapling",
        "browser_port": 0,
        "browser_profile_dir": str(profile_dir),
        "browser_cache_dir": "",
        "browser_headless": bool(headless),
        "browser_version": page.browser_version,
    }
