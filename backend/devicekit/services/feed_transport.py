"""Read one public HTTPS feed at its administrator-selected origin."""
from contextlib import closing, contextmanager
import http.client
import ipaddress
from queue import Empty, Queue
import re
import socket
import ssl
from threading import BoundedSemaphore, Thread, Timer
import time
from urllib.parse import urlsplit

from devicekit.services.feed_documents import MAX_BYTES

DEADLINE = 12
_dns_slots = BoundedSemaphore(4)
HOSTNAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")


def endpoint(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 2048 or any(
            ord(ch) < 33 or ord(ch) >= 127 or ch == "\\" for ch in url):
        raise ValueError("Use an ASCII HTTPS feed address, encoding spaces and international paths.")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        valid = (parts.scheme == "https" and HOSTNAME.fullmatch(host) and parts.port in (None, 443)
                 and parts.username is None and not parts.query and not parts.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Choose an HTTPS feed on port 443 with a public hostname and no URL credentials, query or fragment.")
    return host, parts.path or "/"


def _public(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.scope_id:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def _addresses(host, timeout=DEADLINE):
    # The OS resolver has no per-call timeout. Bound its background work independently.
    if not _dns_slots.acquire(blocking=False):
        raise ValueError("Feed DNS lookups are busy. Try again later.")
    result = Queue(maxsize=1)
    def resolve():
        try:
            result.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except OSError:
            result.put(None)
        finally:
            _dns_slots.release()
    try:
        Thread(target=resolve, name="feed-dns", daemon=True).start()
    except RuntimeError:
        _dns_slots.release()
        raise ValueError("Feed DNS lookup is unavailable. Try again later.") from None
    try:
        addresses = result.get(timeout=timeout)
    except Empty:
        raise TimeoutError from None
    if not addresses or any(family not in (socket.AF_INET, socket.AF_INET6) or not _public(sockaddr[0])
                            for family, _, _, _, sockaddr in addresses):
        raise ValueError("The feed hostname must resolve only to public Internet addresses.")
    return addresses


def fetch(url, credential=None):
    host, path = endpoint(url)
    if credential is not None and (not isinstance(credential, str) or not 1 <= len(credential) <= 4096
                                  or not all(33 <= ord(ch) <= 126 for ch in credential)):
        raise ValueError("The selected vault entry cannot be used as a bearer credential.")
    deadline = time.monotonic() + DEADLINE

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    try:
        addresses = _addresses(host, remaining())
        with closing(_connect(addresses, remaining)) as raw:
            raw.settimeout(remaining())
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as secured:
                # Keep TLS verification and the Host header tied to the reviewed name; the TCP
                # target is the exact validated address. No redirects, proxies or second lookup.
                with _deadline_socket(secured, remaining()), closing(http.client.HTTPSConnection(host, timeout=remaining())) as client:
                    client.sock = secured
                    headers = {"Accept": "application/feed+json, application/json, application/atom+xml, application/rss+xml, text/xml",
                               "Accept-Encoding": "identity", "User-Agent": "DeviceKit/1"}
                    if credential:
                        headers["Authorization"] = "Bearer " + credential
                    client.request("GET", path, headers=headers)
                    with client.getresponse() as response:
                        if response.status != 200:
                            raise ValueError(f"The feed returned HTTP {response.status}.")
                        if response.getheader("Content-Encoding", "identity").lower() != "identity":
                            raise ValueError("The feed must support an uncompressed response.")
                        size = response.getheader("Content-Length")
                        if size and (not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > MAX_BYTES):
                            raise ValueError("The feed exceeds the 512 KiB limit.")
                        data = bytearray()
                        # A final read can close both the response and its TLS
                        # socket. Do not set a timeout on a closed socket.
                        while len(data) <= MAX_BYTES and not response.isclosed():
                            secured.settimeout(remaining())
                            chunk = response.read1(min(16384, MAX_BYTES + 1 - len(data)))
                            if not chunk:
                                break
                            data.extend(chunk)
                        remaining()
                        if len(data) > MAX_BYTES:
                            raise ValueError("The feed exceeds the 512 KiB limit.")
                        if size and len(data) != int(size):
                            raise ValueError("The feed response was incomplete.")
                        return bytes(data)
    except (OSError, http.client.HTTPException):
        raise ValueError("Could not read the feed over verified HTTPS.") from None


def _connect(addresses, remaining):
    for family, socktype, proto, _, address in addresses:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(min(4, remaining()))
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise OSError("No feed address answered")


@contextmanager
def _deadline_socket(sock, seconds):
    def interrupt():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    timer = Timer(seconds, interrupt)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
