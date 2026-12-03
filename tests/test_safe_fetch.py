"""safe_fetch: website fetches cannot reach private networks or exhaust memory.

A business controls the website field of its own map listing, so every URL the scout,
analyzer and email finder fetch is untrusted input.
"""
import socket

import pytest

from gated_outreach import analyzer, emailfinder, runner
from gated_outreach.safe_fetch import FetchRefused, safe_get


def resolver(table):
    """A fake getaddrinfo answering from {host: ip}."""
    def resolve(host, port, *a, **k):
        if host not in table:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port))]
    return resolve


class FakeResponse:
    def __init__(self, status=200, body=b"", location=None, encoding="utf-8"):
        self.status_code = status
        self._body = body
        self.headers = {"Location": location} if location else {}
        self.encoding = encoding
        self.closed = False

    @property
    def is_redirect(self):
        return self.status_code in (301, 302, 303, 307, 308) and "Location" in self.headers

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]

    def close(self):
        self.closed = True


def transport(pages):
    """A fake requests.get serving {url: FakeResponse}, recording every URL asked for."""
    asked = []

    def get(url, **kwargs):
        assert kwargs.get("allow_redirects") is False, "redirects must be followed by safe_get itself"
        assert kwargs.get("stream") is True, "bodies must be streamed so the size cap holds"
        asked.append(url)
        return pages[url]
    get.asked = asked
    return get


PUBLIC = resolver({"shop.example.org": "93.184.216.34", "evil.example.net": "93.184.216.35",
                   "internal.example.net": "10.0.0.5", "meta.example.net": "169.254.169.254",
                   "loop.example.net": "127.0.0.1", "v6loop.example.net": "::1"})


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://shop.example.org/",
    "gopher://shop.example.org/",
    "http://169.254.169.254/computeMetadata/v1/",
    "http://127.0.0.1:8080/",
    "http://10.1.2.3/",
    "http://192.168.0.1/",
    "http://[::1]/",
    "http://0.0.0.0/",
    "http://internal.example.net/",
    "http://meta.example.net/",
    "http://loop.example.net/",
    "http://v6loop.example.net/",
    "http://no-such-host.example.net/",
    "http://user:pw@shop.example.org/",
])
def test_refuses_non_public_targets(url):
    get = transport({})
    with pytest.raises(FetchRefused):
        safe_get(url, timeout=5, get=get, resolve=PUBLIC)
    assert get.asked == []


def test_fetches_a_public_page():
    get = transport({"https://shop.example.org/contact": FakeResponse(body=b"mailto:sam@shop.example.org")})
    r = safe_get("https://shop.example.org/contact", timeout=5, get=get, resolve=PUBLIC)
    assert r.status_code == 200 and "sam@shop.example.org" in r.text


def test_a_redirect_into_a_private_network_is_refused():
    get = transport({"https://evil.example.net/": FakeResponse(302, location="http://169.254.169.254/latest/meta-data/")})
    with pytest.raises(FetchRefused):
        safe_get("https://evil.example.net/", timeout=5, get=get, resolve=PUBLIC)
    assert get.asked == ["https://evil.example.net/"]


def test_a_relative_redirect_to_a_public_page_is_followed():
    get = transport({
        "https://shop.example.org/": FakeResponse(301, location="/home"),
        "https://shop.example.org/home": FakeResponse(body=b"ok"),
    })
    r = safe_get("https://shop.example.org/", timeout=5, get=get, resolve=PUBLIC)
    assert r.text == "ok" and get.asked == ["https://shop.example.org/", "https://shop.example.org/home"]


def test_redirect_loops_stop():
    get = transport({"https://shop.example.org/a": FakeResponse(302, location="https://shop.example.org/a")})
    with pytest.raises(FetchRefused):
        safe_get("https://shop.example.org/a", timeout=5, get=get, resolve=PUBLIC)
    assert len(get.asked) <= 6


def test_the_body_is_capped():
    big = FakeResponse(body=b"x" * 5_000_000)
    get = transport({"https://shop.example.org/": big})
    r = safe_get("https://shop.example.org/", timeout=5, get=get, resolve=PUBLIC, max_bytes=100_000)
    assert len(r.text) <= 100_000 and big.closed


def test_analyzer_and_finder_use_safe_get_by_default(monkeypatch):
    """The default fetcher in both callers must be the guarded one, not requests.get."""
    assert analyzer.check_website.__defaults__[-1] is safe_get
    assert emailfinder.find_contact_email.__defaults__[-1] is safe_get


def test_analyzer_treats_a_refused_url_as_down():
    status, _ = analyzer.check_website("http://169.254.169.254/")
    assert status == "down"


def test_finder_finds_nothing_on_a_refused_url():
    assert emailfinder.find_contact_email("http://127.0.0.1/") == ""


# ---- run ids become file paths -----------------------------------------------

@pytest.mark.parametrize("bad", ["../etc", "a/b", "studio-2030-01-04/../../x", "", ".hidden", "A" * 200, "x\n"])
def test_run_ids_that_could_escape_the_runs_folder_are_refused(bad):
    for build in (runner.checkpoint_object, runner.decisions_object, runner.lock_object, runner.local_checkpoint):
        with pytest.raises(ValueError):
            build(bad)


def test_normal_run_ids_still_work():
    for rid in ("studio-2030-01-04", "studio-2030-01-04-dry", "studio-2030-01-04-test-dry", "my_run.2"):
        assert rid in runner.checkpoint_object(rid)
