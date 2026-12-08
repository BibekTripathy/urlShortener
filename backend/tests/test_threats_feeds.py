"""M7 A, threat sources without the app: URL normalization, URLhaus feed parsing and
download, and the Safe Browsing Lookup client. All HTTP is an httpx.MockTransport."""

import json

import httpx
import pytest

from app import threat_feeds
from app.threat_feeds import (
    SourceError,
    fetch_urlhaus_feed,
    normalize_url,
    parse_feed,
    safe_browsing_batch,
    url_hash,
)

KEY = "urlhaus-key-0123456789"
TEMPLATE = "https://urlhaus-api.abuse.ch/v2/files/exports/{auth_key}/urls_recent.txt"


def mock_http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- normalize_url -------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # scheme and host are case-insensitive
        ("HTTP://EVIL.Example/Path", "http://evil.example/Path"),
        # ...but path and query are kept exactly (case, encoding, order)
        ("http://evil.example/A%2Fb?Z=1&a=2", "http://evil.example/A%2Fb?Z=1&a=2"),
        # IDN: Unicode and uppercase Unicode both become punycode
        ("http://Bücher.Example/x", "http://xn--bcher-kva.example/x"),
        ("http://BÜCHER.example/x", "http://xn--bcher-kva.example/x"),
        ("http://xn--bcher-kva.example/x", "http://xn--bcher-kva.example/x"),
        # explicit default ports are dropped
        ("http://evil.example:80/x", "http://evil.example/x"),
        ("https://evil.example:443/x", "https://evil.example/x"),
        # non-default ports are kept (and 443 on http is not a default port)
        ("http://evil.example:8080/x", "http://evil.example:8080/x"),
        ("http://evil.example:443/x", "http://evil.example:443/x"),
        ("https://evil.example:80/x", "https://evil.example:80/x"),
        # fragment dropped
        ("http://evil.example/x#section", "http://evil.example/x"),
        # empty path becomes "/", also with a query
        ("http://evil.example", "http://evil.example/"),
        ("http://evil.example?q=1", "http://evil.example/?q=1"),
        ("http://evil.example#frag", "http://evil.example/"),
        # userinfo dropped (same resource; no free bypass with `x@`)
        ("http://user:pw@evil.example/x", "http://evil.example/x"),
        ("http://google.com@evil.example/x", "http://evil.example/x"),
        # trailing dot dropped (same DNS name)
        ("http://evil.example./x", "http://evil.example/x"),
        # an empty query marker is no query
        ("http://evil.example/x?", "http://evil.example/x"),
        # IP literals
        ("http://192.0.2.1:8080/x", "http://192.0.2.1:8080/x"),
        ("http://[2001:DB8::1]/x", "http://[2001:db8::1]/x"),
        ("http://[2001:db8::1]:80/x", "http://[2001:db8::1]/x"),
        # surrounding whitespace (feed lines, pasted URLs)
        ("  https://evil.example/x \t", "https://evil.example/x"),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not a url",
        "evil.example/x",  # no scheme
        "ftp://evil.example/x",
        "javascript:alert(1)",
        "http://",  # no host
        "http://:80/",
        "http://evil.example:99999/",  # port out of range
        "http://evil.example:abc/",
        "http://[evil.example/",  # broken IPv6 bracket
    ],
)
def test_normalize_url_rejects(raw):
    assert normalize_url(raw) is None


def test_every_spelling_has_one_hash():
    spellings = ["HTTP://Evil.Example:80/x#a", "http://u@evil.example./x", "http://evil.example/x"]
    assert len({url_hash(normalize_url(s)) for s in spellings}) == 1
    digest = url_hash("http://evil.example/x")
    assert len(digest) == 64 and int(digest, 16) >= 0  # sha256 hex
    assert url_hash("http://evil.example/\ud800")  # a lone surrogate doesn't raise


# --- parse_feed ----------------------------------------------------------------------------

def test_parse_feed_skips_comments_blanks_and_junk():
    text = (
        "################################################################\r\n"
        "# abuse.ch URLhaus Database Dump (CSV - recent URLs)\r\n"
        "#\r\n"
        "\r\n"
        "http://evil.example/a.exe\r\n"
        "https://phish.example/login?x=1\n"
        "not a url at all\n"
        "ftp://files.example/x\n"
        "<html><body>oops</body></html>\n"
        "   \n"
        "HTTP://EVIL.example:80/a.exe#dup\n"  # same URL, other spelling
        "http://evil.example/a.exe\n"  # exact duplicate
        "http://last.example/no-newline"
    )
    assert parse_feed(text) == [
        "http://evil.example/a.exe",
        "https://phish.example/login?x=1",
        "http://last.example/no-newline",
    ]


def test_parse_feed_empty():
    assert parse_feed("") == []
    assert parse_feed("# only comments\n\n#\n") == []


# --- URLhaus download ----------------------------------------------------------------------

async def test_fetch_sends_key_in_path_and_header():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="http://evil.example/\n")

    text = await fetch_urlhaus_feed(mock_http(handler), TEMPLATE, KEY)
    assert text == "http://evil.example/\n"
    (req,) = seen
    assert req.method == "GET"
    assert str(req.url) == f"https://urlhaus-api.abuse.ch/v2/files/exports/{KEY}/urls_recent.txt"
    assert req.headers["Auth-Key"] == KEY


@pytest.mark.parametrize(
    ("status", "hint"),
    [(401, "URLHAUS_AUTH_KEY"), (403, "URLHAUS_AUTH_KEY"), (404, "URLHAUS_FEED_URL"),
     (410, "keyless"), (500, "HTTP 500"), (503, "HTTP 503")],
)
async def test_fetch_error_status_is_a_safe_source_error(status, hint):
    http = mock_http(lambda r: httpx.Response(status, text=f"error for {r.url}"))
    with pytest.raises(SourceError) as info:
        await fetch_urlhaus_feed(http, TEMPLATE, KEY)
    assert f"HTTP {status}" in str(info.value) and hint in str(info.value)
    assert KEY not in str(info.value)
    assert info.value.__context__ is None or KEY not in str(info.value.__context__)


async def test_fetch_transport_error_hides_the_url():
    def handler(request: httpx.Request) -> httpx.Response:
        # httpx's own messages contain the URL; ours must not.
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    with pytest.raises(SourceError) as info:
        await fetch_urlhaus_feed(mock_http(handler), TEMPLATE, KEY)
    assert str(info.value) == "download failed (ConnectError)"
    assert info.value.__suppress_context__  # raised `from None`: no chained httpx message


async def test_fetch_follows_https_redirect_on_same_host_with_key():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("urls_recent.txt"):
            return httpx.Response(302, headers={"Location": "/v2/files/download/abc.txt"})
        return httpx.Response(200, text="http://evil.example/\n")

    assert await fetch_urlhaus_feed(mock_http(handler), TEMPLATE, KEY)
    assert [r.headers.get("Auth-Key") for r in seen] == [KEY, KEY]


async def test_fetch_redirect_to_other_host_drops_the_key_header():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "urlhaus-api.abuse.ch":
            return httpx.Response(302, headers={"Location": "https://cdn.example/file.txt"})
        return httpx.Response(200, text="http://evil.example/\n")

    assert await fetch_urlhaus_feed(mock_http(handler), TEMPLATE, KEY)
    assert seen[1].url.host == "cdn.example" and "Auth-Key" not in seen[1].headers
    assert KEY not in str(seen[1].url)


async def test_fetch_refuses_plain_http_redirect_and_loops():
    downgrade = mock_http(lambda r: httpx.Response(301, headers={"Location": "http://x.example/"}))
    with pytest.raises(SourceError, match="not https"):
        await fetch_urlhaus_feed(downgrade, TEMPLATE, KEY)

    loop = mock_http(lambda r: httpx.Response(302, headers={"Location": "/again"}))
    with pytest.raises(SourceError, match="too many redirects"):
        await fetch_urlhaus_feed(loop, TEMPLATE, KEY)

    with pytest.raises(SourceError, match="not https"):  # nor a plain-http feed URL
        await fetch_urlhaus_feed(loop, TEMPLATE.replace("https:", "http:"), KEY)


async def test_fetch_caps_the_download_size(monkeypatch):
    monkeypatch.setattr(threat_feeds, "MAX_FEED_BYTES", 1000)
    big = mock_http(lambda r: httpx.Response(200, content=b"http://evil.example/\n" * 100))
    with pytest.raises(SourceError, match="larger than 1000 bytes"):
        await fetch_urlhaus_feed(big, TEMPLATE, KEY)


# --- Safe Browsing -------------------------------------------------------------------------

async def test_safe_browsing_request_shape_and_mapping():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"matches": [
            {"threatType": "UNWANTED_SOFTWARE", "platformType": "ANY_PLATFORM",
             "threatEntryType": "URL", "threat": {"url": "http://evil.example/"},
             "cacheDuration": "300s"},
            # several types for one URL: the most severe one (MALWARE) wins
            {"threatType": "MALWARE", "threat": {"url": "http://evil.example/"}},
            {"threatType": "SOCIAL_ENGINEERING", "threat": {"url": "https://phish.example/"}},
            {"threatType": "MALWARE", "threat": {"url": "http://not-sent.example/"}},
            {"threatType": "MALWARE"},  # malformed: ignored
        ]})

    urls = ["http://evil.example/", "https://phish.example/", "https://clean.example/"]
    found = await safe_browsing_batch(mock_http(handler), "g-key", urls)
    assert found == {"http://evil.example/": "MALWARE",
                     "https://phish.example/": "SOCIAL_ENGINEERING"}

    (req,) = seen
    assert str(req.url) == "https://safebrowsing.googleapis.com/v4/threatMatches:find"
    assert req.method == "POST" and req.headers["X-Goog-Api-Key"] == "g-key"
    assert "key=" not in str(req.url)  # never in the URL
    body = json.loads(req.content)
    assert body["client"]["clientId"] and body["client"]["clientVersion"]
    info = body["threatInfo"]
    assert info["threatTypes"] == ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE",
                                   "POTENTIALLY_HARMFUL_APPLICATION"]
    assert info["platformTypes"] == ["ANY_PLATFORM"]
    assert info["threatEntryTypes"] == ["URL"]
    assert info["threatEntries"] == [{"url": u} for u in urls]


async def test_safe_browsing_empty_object_means_no_matches():
    http = mock_http(lambda r: httpx.Response(200, json={}))
    assert await safe_browsing_batch(http, "g", ["http://a.example/"]) == {}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": {"code": 500}}),
        httpx.Response(400, json={"error": {"message": "API key not valid"}}),
        httpx.Response(429, json={}),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={"matches": "nope"}),
        httpx.Response(200, json=["not", "an", "object"]),
    ],
)
async def test_safe_browsing_errors_raise_source_error(response):
    with pytest.raises(SourceError):
        await safe_browsing_batch(mock_http(lambda r: response), "g", ["http://a.example/"])


async def test_safe_browsing_timeout_raises_source_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(SourceError, match="ReadTimeout"):
        await safe_browsing_batch(mock_http(handler), "g", ["http://a.example/"])


async def test_safe_browsing_batch_size_is_enforced():
    with pytest.raises(ValueError):
        await safe_browsing_batch(mock_http(lambda r: httpx.Response(200, json={})), "g",
                                  [f"http://h{i}.example/" for i in range(501)])
