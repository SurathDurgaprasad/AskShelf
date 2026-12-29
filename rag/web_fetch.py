"""Download one public HTTPS page. No cookies, scripts or follow-on requests."""
import hashlib
import http.client
import ipaddress
import re
import socket
import ssl
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import Problem
from .readers import MAX_BYTES

TYPES = {"application/pdf": "pdf", "text/plain": "txt", "text/csv": "csv", "text/markdown": "md",
         "text/html": "html", "application/xhtml+xml": "html"}


def parse(url):
    if len(url) > 2048 or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        raise Problem("Enter an HTTPS address without spaces or credentials.")
    try:
        p = urlsplit(url)
        host = (p.hostname or "").encode("idna").decode("ascii").lower()
        if p.scheme != "https" or p.username is not None or p.password is not None or p.port not in (None, 443):
            raise ValueError
        if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}", host):
            raise ValueError
        if host.endswith((".local", ".internal", ".localhost", ".home", ".lan", ".onion")):
            raise ValueError
    except (ValueError, UnicodeError):
        raise Problem("Use a public HTTPS address. Save private or internal pages as files and add those.")
    return urlsplit(urlunsplit(("https", host, quote(p.path or "/", safe="/%:@!$&'()*+,;=-._~"),
                                quote(p.query, safe="=&?@/:%+!$,;()*'-._~"), "")))


def resolve(host):
    # Pin one IPv4 answer and reject any private address among them.
    rows = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    for row in rows:
        ip = ipaddress.ip_address(row[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise Problem("That is not a public address.")
    if not rows:
        raise Problem("No public address found.")
    return rows[0][4]


class Pinned(http.client.HTTPSConnection):
    def connect(self):
        target = resolve(self.host)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(18)
        try:
            sock.connect(target)
            self.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def fetch(url):
    """Return (final url, file name, data). The name depends only on the address asked for."""
    p = parse(url.strip())
    original = p.geturl()
    for _ in range(4):
        conn = Pinned(p.hostname, 443, timeout=18)
        try:
            conn.request("GET", p.path + ("?" + p.query if p.query else ""),
                         headers={"User-Agent": "GenericRAG/1.0", "Accept-Encoding": "identity"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                target = parse(urljoin(p.geturl(), r.getheader("Location", "")))
                if target.hostname != p.hostname:
                    raise Problem("That link goes to another site. Use the final address instead.")
                p = target
                continue
            if r.status != 200:
                raise Problem(f"The page returned HTTP {r.status}.")
            ext = TYPES.get(r.headers.get_content_type())
            if not ext:
                raise Problem("Only web pages, PDF, text and CSV can be saved. Download the file and add it.")
            data = r.read(MAX_BYTES + 1)
            if not data or len(data) > MAX_BYTES or r.getheader("Content-Encoding", "identity").lower() != "identity":
                raise Problem("The page is empty, compressed or larger than 50 MB.")
            if ext != "pdf":
                data = data.decode(r.headers.get_content_charset() or "utf-8", "replace").encode("utf-8")
            stem = re.sub(r"[^a-zA-Z0-9._ -]+", " ", urlsplit(original).path).strip()[:55]
            host = urlsplit(original).hostname[:70]
            name = f"{host}{' - ' + stem if stem else ''} {hashlib.sha256(original.encode()).hexdigest()[:6]}.{ext}"
            return original, name, data
        except (OSError, UnicodeError, LookupError, http.client.HTTPException):
            raise Problem("Could not download the page. Check the connection and the address.")
        finally:
            conn.close()
    raise Problem("Too many redirects. Use the final page address.")
