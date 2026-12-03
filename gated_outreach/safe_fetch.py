"""Guarded HTTP GET for URLs that come from untrusted listings.

A business controls the website field of its own map listing, so the scout, analyzer
and email finder must treat every website URL as hostile:

  * http and https only, no credentials in the URL;
  * every hop (the first URL and each redirect) must resolve only to public addresses,
    so a listing cannot point the job at a cloud metadata service, localhost or a
    private network, directly or through a redirect;
  * redirects are followed here, one hop at a time, at most MAX_REDIRECTS;
  * the body is streamed and cut at `max_bytes`, so a huge page cannot exhaust memory.

Residual risk: a name is resolved for the check and again by the HTTP client, so a DNS
answer that changes in between (rebinding) is not covered. Run the job without access
to anything sensitive on its network, as you would any crawler.
"""
import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urljoin, urlsplit

import requests

MAX_REDIRECTS = 5
MAX_BYTES = 1_000_000


class FetchRefused(Exception):
    """The URL, or a redirect it led to, is not a public http(s) address."""


@dataclass
class Page:
    status_code: int
    text: str
    url: str


def _check_target(url: str, resolve: Callable) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchRefused(f"scheme not allowed: {parts.scheme or '(none)'}")
    if parts.username or parts.password:
        raise FetchRefused("credentials in URL")
    host = parts.hostname
    if not host:
        raise FetchRefused("no host")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as e:
        raise FetchRefused(f"bad port: {e}") from None
    try:
        answers = resolve(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as e:
        raise FetchRefused(f"cannot resolve {host}: {e}") from None
    if not answers:
        raise FetchRefused(f"cannot resolve {host}")
    for answer in answers:
        ip = ipaddress.ip_address(answer[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise FetchRefused(f"{host} resolves to a non-public address")


def safe_get(url: str, timeout: float = 8, allow_redirects: bool = True, *,
             max_bytes: int = MAX_BYTES, get: Callable = requests.get,
             resolve: Callable = socket.getaddrinfo) -> Page:
    """GET `url` under the rules above. Raises FetchRefused for a refused target.

    Same call shape as requests.get(url, timeout=..., allow_redirects=...) for the
    attributes the callers use (status_code, text), so it is a drop-in default.
    """
    for _ in range(MAX_REDIRECTS + 1):
        _check_target(url, resolve)
        r = get(url, timeout=timeout, allow_redirects=False, stream=True)
        try:
            location = r.headers.get("Location") if r.status_code in (301, 302, 303, 307, 308) else None
            if location and allow_redirects:
                url = urljoin(url, location)
                continue
            body, size = [], 0
            for chunk in r.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                body.append(chunk[:max_bytes - size])
                size += len(body[-1])
                if size >= max_bytes:
                    break
            raw = b"".join(body)
            return Page(r.status_code, raw.decode(r.encoding or "utf-8", errors="replace"), url)
        finally:
            r.close()
    raise FetchRefused(f"more than {MAX_REDIRECTS} redirects")
