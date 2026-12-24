"""Bounded CDN retrieval; pin a validated public address and verify TLS host.

No redirects, proxy environment, cookies, arbitrary URLs or credentials.
Container/magic validation is not a decoder, malware scan or full coverage.
"""
import hashlib
import http.client
import ipaddress
import re
import socket
import ssl
import tempfile
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from .comments import _safe_url, _META_CDN

MAX_BYTES={"image":20*1024*1024,"gif":32*1024*1024,"video":100*1024*1024}
TIME_LIMIT=90


class MediaUnavailable(Exception):
    pass


class MediaRetry(Exception):
    pass


def source_host(url,kind):
    if kind not in MAX_BYTES:
        return None
    safe=_safe_url(url,_META_CDN+("giphy.com","tenor.com"))
    if not safe:
        return None
    host=urlsplit(safe).hostname
    if any(host==d or host.endswith("."+d) for d in _META_CDN):
        return host
    if kind=="gif" and (re.fullmatch(r"(?:media[0-9]*|i)\.giphy\.com",host)
                        or re.fullmatch(r"(?:media[0-9]*|c)\.tenor\.com",host)):
        return host
    return None


def public_address(host):
    try:
        answers=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
        ips=[ipaddress.ip_address(a[4][0]) for a in answers]
    except (OSError,ValueError):
        raise MediaRetry("Media DNS unavailable") from None
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                      or getattr(ip,"ipv4_mapped",None) is not None for ip in ips):
        raise MediaUnavailable("Media address is not public")
    return str(ips[0])


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,host,address):
        super().__init__(host,443,timeout=10,context=ssl.create_default_context())
        self.address=address

    def connect(self):
        sock=socket.create_connection((self.address,443),timeout=self.timeout)
        try:
            self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def detect_mime(kind,head,header):
    mime=None
    if kind=="image":
        if head.startswith(b"\xff\xd8\xff"):
            mime="image/jpeg"
        elif head.startswith(b"\x89PNG\r\n\x1a\n"):
            mime="image/png"
        elif head[:4]==b"RIFF" and head[8:12]==b"WEBP":
            mime="image/webp"
    elif kind=="gif" and head.startswith((b"GIF87a",b"GIF89a")):
        mime="image/gif"
    elif kind=="video":
        if head[4:8]==b"ftyp":
            mime="video/mp4"
        elif head.startswith(b"\x1a\x45\xdf\xa3") and header=="video/webm":
            mime="video/webm"
    if not mime or header not in (mime,"application/octet-stream",""):
        raise MediaUnavailable("Media container or content type unsupported")
    return mime


@contextmanager
def download_media(url,kind):
    host=source_host(url,kind)
    if host is None:
        raise MediaUnavailable("Permitted media source unavailable")
    conn=None
    started=time.monotonic()
    try:
        address=public_address(host)
        conn=PinnedHTTPS(host,address)
        parsed=urlsplit(url)
        target=(parsed.path or "/")+("?" + parsed.query if parsed.query else "")
        conn.request("GET",target,headers={"Accept-Encoding":"identity","Accept":"*/*"})
        response=conn.getresponse()
        if response.status in (408,429,500,502,503,504):
            raise MediaRetry("Media provider temporarily unavailable")
        if response.status!=200 or response.getheader("Content-Encoding","identity").lower()!="identity":
            raise MediaUnavailable("Media source unavailable or redirect rejected")
        header=response.getheader("Content-Type","").split(";",1)[0].strip().lower()
        length=response.getheader("Content-Length")
        limit=MAX_BYTES[kind]
        if length is not None and (not length.isascii() or not length.isdigit() or len(length)>12 or not 0<int(length)<=limit):
            raise MediaUnavailable("Media exceeds size policy")
        with tempfile.TemporaryFile(mode="w+b") as tmp:
            size=0
            sha=hashlib.sha256()
            prefix=b""
            while True:
                if time.monotonic()-started>TIME_LIMIT:
                    raise MediaRetry("Media transfer timed out")
                chunk=response.read1(min(65536,limit-size+1))
                if not chunk:
                    break
                size+=len(chunk)
                if size>limit:
                    raise MediaUnavailable("Media exceeds size policy")
                prefix=(prefix+chunk)[:32] if len(prefix)<32 else prefix
                sha.update(chunk)
                tmp.write(chunk)
            if not size or (length is not None and size!=int(length)):
                raise MediaRetry("Incomplete media transfer")
            mime=detect_mime(kind,prefix,header)
            tmp.seek(0)
            yield tmp,sha.hexdigest(),size,mime
    except (OSError,http.client.HTTPException,ssl.SSLError):
        raise MediaRetry("Media network transfer failed") from None
    finally:
        if conn is not None:
            conn.close()
