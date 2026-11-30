"""Guard SeleniumBase's local default-port probe inside this worker only."""
import socket
from urllib.parse import urlsplit
import requests

blocked_probes=0

def install_probe_guard():
    original=requests.sessions.Session.request
    def guarded(session,method,url,*args,**kwargs):
        global blocked_probes
        parsed=urlsplit(url)
        if parsed.hostname in ('127.0.0.1','localhost','::1') and parsed.port==9222:
            blocked_probes+=1
            raise requests.exceptions.ConnectionError('blocked SeleniumBase default CDP port probe')
        return original(session,method,url,*args,**kwargs)
    requests.sessions.Session.request=guarded

def free_debug_port():
    # SeleniumBase cannot inherit an already-bound socket; ownership is rechecked after launch.
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as ipv4:
        ipv4.bind(('127.0.0.1',0));port=ipv4.getsockname()[1]
        with socket.socket(socket.AF_INET6,socket.SOCK_STREAM) as ipv6:
            ipv6.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1)
            ipv6.bind(('::1',port))
        return port

def verify_debug_owner(port):
    import os,psutil
    mine=psutil.Process(os.getpid())
    family={mine.pid}|{p.pid for p in mine.children(recursive=True)}
    listeners=[c for c in psutil.net_connections(kind='tcp') if c.status==psutil.CONN_LISTEN and c.laddr.port==port]
    if not listeners or any(c.pid not in family for c in listeners):
        raise RuntimeError('CDP listener ownership could not be verified')

