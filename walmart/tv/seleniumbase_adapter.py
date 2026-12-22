"""Process bridge for isolated SeleniumBase venv; caller controls request timing."""
import json,os,queue,subprocess,threading
from pathlib import Path
ROOT=Path(__file__).parent


def has_visible_desktop():
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL('user32')
    station = user32.GetProcessWindowStation
    station.argtypes = ()
    station.restype = wintypes.HANDLE
    get_info = user32.GetUserObjectInformationW
    get_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                        ctypes.POINTER(wintypes.DWORD))
    get_info.restype = wintypes.BOOL
    # USEROBJECTFLAGS has two BOOLs followed by the display flags DWORD.
    flags = (wintypes.DWORD * 3)()
    UOI_FLAGS, WSF_VISIBLE = 1, 1
    return bool(get_info(station(), UOI_FLAGS, ctypes.byref(flags), ctypes.sizeof(flags), None)
                and flags[2] & WSF_VISIBLE)


class SeleniumBaseSession:
    def __init__(self, *, headed=False):
        self.messages=queue.Queue();self.errors=[]
        python=os.environ.get('WALMART_SELENIUMBASE_PYTHON') or str(ROOT/'seleniumbase-venv'/'Scripts'/'python.exe')
        env=os.environ.copy();env['PYTHONUTF8']='1'
        command = [str(python), '-u', str(ROOT / 'seleniumbase_worker.py')]
        if headed:
            command.append('--headed')
        self.process=subprocess.Popen(command,cwd=str(ROOT),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8',errors='replace',text=True,bufsize=1,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        def out():
            for line in self.process.stdout:self.messages.put(line)
            self.messages.put(None)
        def err():
            for line in self.process.stderr:self.errors.append(line[-500:]);self.errors[:]=self.errors[-20:]
        threading.Thread(target=out,daemon=True).start();threading.Thread(target=err,daemon=True).start()
        try:
            reply=self._read(120)
            if reply.get('status')!='ready':raise RuntimeError(reply.get('error','startup failed'))
            self.debug_port=reply['debug_port'];self.blocked_probes=reply['blocked_probes']
        except BaseException:self.close();raise
    def _read(self,timeout):
        try:line=self.messages.get(timeout=timeout)
        except queue.Empty:raise TimeoutError('SeleniumBase worker timed out')
        if line is None:raise RuntimeError('SeleniumBase worker exited: '+' '.join(self.errors[-3:]))
        return json.loads(line)
    def _request(self,request,timeout=90):
        try:
            self.process.stdin.write(json.dumps(request)+'\n');self.process.stdin.flush()
            reply=self._read(timeout)
            if reply.get('status')!='ok':raise RuntimeError(reply.get('error','fetch failed'))
            return tuple(reply['result'])
        except BaseException:
            self.close()
            raise
    def get(self,url):
        return self._request({'op':'fetch','url':url})
    def snapshot(self, timeout=90):
        """Read the active page without navigation or a new retailer request."""
        return self._request({'op':'snapshot'}, timeout)
    def verification_screenshot(self, url, path):
        error, = self._request({'op': 'verification_screenshot', 'url': url, 'path': str(path)}, 15)
        return error
    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.write('{"op":"close"}\n');self.process.stdin.flush();self.process.wait(timeout=10)
            except Exception:
                if os.name=='nt':subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                else:self.process.terminate()
                self.process.wait(timeout=10)
        for stream in (self.process.stdin,self.process.stdout,self.process.stderr):
            if stream:stream.close()

def open_route():
    session=SeleniumBaseSession();return session.get,session.close


