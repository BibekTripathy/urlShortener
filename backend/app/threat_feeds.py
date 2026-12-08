"""Threat sources for malicious-URL scanning: URL normalization, the URLhaus feed download
and the Google Safe Browsing v4 Lookup API.

Only HTTP and parsing live here, no database and no app state (threats.py owns those), so
each function can be unit-tested with an `httpx.MockTransport`.

Secrets. abuse.ch puts the URLhaus Auth-Key in the URL PATH of its file exports, and the
Safe Browsing key authenticates every request. Neither may ever reach a log line, so:
- this module never logs a URL it requested;
- errors are turned into `SourceError`s whose message we write ourselves (what failed, an
  HTTP status, an exception *type*), never `str(exc)` of an httpx error: HTTPStatusError,
  ConnectError and friends embed the request URL, and with it the key;
- they are raised `from None`, so a traceback printed later doesn't carry the original
  httpx exception (and its message) along as `__context__`;
- httpx itself logs every request URL at INFO; threats.py raises its logger to WARNING.
"""

import asyncio
import hashlib
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

DEFAULT_PORTS = {"http": 80, "https": 443}

# URLhaus download limits. The 30-day "recent" list is a few MB; anything near the cap is
# not the file we expect, and we must not buffer an unbounded body in a serverless function.
MAX_FEED_BYTES = 50 * 1024 * 1024
MAX_FEED_REDIRECTS = 3
FEED_DEADLINE_SECONDS = 90.0  # whole download, on top of httpx's per-read timeout

SAFE_BROWSING_URL = "https://safebrowsing.googleapis.com/v4/threatMatches:find"
SAFE_BROWSING_BATCH = 500  # the Lookup API's maximum threatEntries per request
# Also the priority order when Google reports several threat types for one URL.
SAFE_BROWSING_THREAT_TYPES = (
    "MALWARE",
    "SOCIAL_ENGINEERING",
    "UNWANTED_SOFTWARE",
    "POTENTIALLY_HARMFUL_APPLICATION",
)
# Identifies the software, not the user (the API asks for a client id + version).
SAFE_BROWSING_CLIENT = {"clientId": "shrt-url-shortener", "clientVersion": "1.0"}


class SourceError(Exception):
    """A threat source could not be used this time. The message is always safe to log: it is
    written by this module and never contains a URL or a key."""


# --- normalization -----------------------------------------------------------------------

def normalize_url(url: str) -> str | None:
    """The canonical spelling used to match a URL against the URLhaus list (both sides, the
    feed and our links, go through this). Returns None for anything that is not an absolute
    http(s) URL with a host.

    Rules, and why:
    - scheme and host lower-cased: both are case-insensitive, so `HTTP://EVIL.com` is the
      same resource as `http://evil.com`.
    - IDN host -> punycode (`bücher.example` -> `xn--bcher-kva.example`), so the Unicode and
      the ASCII spelling of one host match. Python's codec is IDNA 2003 (e.g. `ß` -> `ss`),
      a slight over-match at worst; a host it can't encode keeps its lower-cased form.
    - default port dropped (80 for http, 443 for https), any other port kept: `:443` on
      https is the same server, `:8443` is a different one.
    - one trailing dot on the host dropped: `evil.com.` is the same DNS name as `evil.com`,
      and would otherwise be a free way around an exact match.
    - userinfo dropped: `http://user:pw@evil.com/x` fetches the same resource as
      `http://evil.com/x` (the credentials are only sent as a header). Keeping it would let
      `http://anything@evil.com/x` dodge the list; dropping it also means we never pass
      credentials embedded in a URL on to Google.
    - fragment dropped: it never reaches the server.
    - empty path -> "/": `http://evil.com` and `http://evil.com/` are the same request.
    - path and query otherwise kept byte-for-byte: no percent-decoding, no `..` resolution,
      no parameter sorting. Those can change which resource a server returns, and an exact
      list can't know; Safe Browsing does its own, fuller canonicalization on its side.
    """
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        if scheme not in DEFAULT_PORTS:
            return None
        host = parts.hostname  # already lower-cased, without userinfo, port and [ ]
        port = parts.port  # ValueError for a non-numeric or out-of-range port
    except (ValueError, AttributeError):
        return None
    host = (host or "").removesuffix(".")
    if not host:
        return None
    if ":" in host:  # IPv6 literal: put the brackets back
        host = f"[{host}]"
    else:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            pass  # e.g. an empty or over-long label: still deterministic, just not punycode
    netloc = host if port is None or port == DEFAULT_PORTS[scheme] else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def url_hash(normalized: str) -> str:
    """sha256 hex of a normalized URL: the `threat_urls.url_hash` key. `surrogatepass` so a
    lone surrogate (possible in JSON input) can't make hashing raise."""
    return hashlib.sha256(normalized.encode("utf-8", "surrogatepass")).hexdigest()


# --- URLhaus -------------------------------------------------------------------------------

def parse_feed(text: str) -> list[str]:
    """The URLhaus plain-text list -> normalized URLs, de-duplicated, in feed order.

    Format: one URL per line, `#` comment lines, blank lines. CRLF line ends and junk lines
    (anything that doesn't normalize to an http(s) URL) are tolerated and skipped:
    one bad line must not cost us the whole list. De-duplicated because `url_hash` is
    UNIQUE: two spellings of one URL (`HTTP://X/` and `http://x/`) are one row."""
    seen: dict[str, None] = {}  # an ordered set
    for line in text.splitlines():  # splits on \n, \r\n and \r
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        normalized = normalize_url(line)
        if normalized is not None:
            seen.setdefault(normalized)
    return list(seen)


def _status_hint(status: int) -> str:
    if status in (401, 403):
        return " (check URLHAUS_AUTH_KEY)"
    if status == 410:
        return " (keyless downloads are retired; check URLHAUS_FEED_URL)"
    if status == 404:
        return " (check URLHAUS_FEED_URL)"
    return ""


async def fetch_urlhaus_feed(http: httpx.AsyncClient, url_template: str, auth_key: str) -> str:
    """Download the URLhaus list and return its text. Raises SourceError on any failure.

    The key goes where abuse.ch wants it for file exports, in the path (`{auth_key}` in
    URLHAUS_FEED_URL), and also as the `Auth-Key` header that their query API uses
    (harmless here, and it keeps working if the export moves to header auth).

    Redirects are followed by hand instead of `follow_redirects=True` (the shared client
    has it off on purpose):
    - every hop must be https: the key is in the path, so a plain-http hop would put it on
      the wire in clear text;
    - httpx only strips `Authorization` on a cross-origin redirect, not a custom header like
      `Auth-Key`, so we drop it ourselves as soon as a redirect leaves the original host
      (an export served from a CDN / object store must not receive our key);
    - at most MAX_FEED_REDIRECTS hops.
    The body is streamed and capped at MAX_FEED_BYTES (after httpx's gzip decoding, so a
    compression bomb is capped too)."""
    url = url_template.replace("{auth_key}", quote(auth_key, safe=""))
    origin = urlsplit(url).netloc.lower()
    headers = {"Auth-Key": auth_key}
    try:
        async with asyncio.timeout(FEED_DEADLINE_SECONDS):
            for _ in range(MAX_FEED_REDIRECTS + 1):
                if urlsplit(url).scheme != "https":
                    raise SourceError("feed URL is not https; refusing to send the key")
                async with http.stream("GET", url, headers=headers) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise SourceError(f"HTTP {response.status_code} without Location")
                        url = urljoin(url, location)
                        if urlsplit(url).netloc.lower() != origin:
                            headers = {}  # never hand the key to another host
                        continue
                    if response.status_code != 200:
                        status = response.status_code
                        raise SourceError(f"HTTP {status}{_status_hint(status)}")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_FEED_BYTES:
                            raise SourceError(f"feed larger than {MAX_FEED_BYTES} bytes")
                    return body.decode("utf-8", "replace")
            raise SourceError("too many redirects")
    except TimeoutError:
        raise SourceError("download timed out") from None
    except httpx.HTTPError as exc:
        raise SourceError(f"download failed ({type(exc).__name__})") from None


# --- Google Safe Browsing ----------------------------------------------------------------

async def safe_browsing_batch(
    http: httpx.AsyncClient, api_key: str, urls: list[str]
) -> dict[str, str]:
    """Look up at most SAFE_BROWSING_BATCH URLs with one v4 `threatMatches:find` request.
    Returns {url: threatType} for the matches only (`{}` from Google = nothing found).
    Raises SourceError for a non-200, invalid JSON or a transport error.

    The key goes in the `X-Goog-Api-Key` header, not `?key=`: a query parameter ends up in
    request URLs, and request URLs end up in logs and error messages.

    Google echoes `threat.url` exactly as we sent it, so matches map back to our input by
    plain string equality; anything we didn't send is ignored."""
    if len(urls) > SAFE_BROWSING_BATCH:
        raise ValueError(f"at most {SAFE_BROWSING_BATCH} URLs per request")
    body = {
        "client": SAFE_BROWSING_CLIENT,
        "threatInfo": {
            "threatTypes": list(SAFE_BROWSING_THREAT_TYPES),
            "platformTypes": ["ANY_PLATFORM"],
            "threatEntryTypes": ["URL"],
            "threatEntries": [{"url": u} for u in urls],
        },
    }
    try:
        response = await http.post(
            SAFE_BROWSING_URL, json=body, headers={"X-Goog-Api-Key": api_key}
        )
    except httpx.HTTPError as exc:
        raise SourceError(f"request failed ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise SourceError(f"HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise SourceError("response is not valid JSON") from None
    matches = data.get("matches", []) if isinstance(data, dict) else None
    if not isinstance(matches, list):
        raise SourceError("unexpected response shape")

    sent = set(urls)
    rank = {t: i for i, t in enumerate(SAFE_BROWSING_THREAT_TYPES)}
    found: dict[str, str] = {}
    for match in matches:
        try:
            url, threat = match["threat"]["url"], match["threatType"]
        except (KeyError, TypeError):
            continue  # one malformed match doesn't spoil the others
        if url not in sent or not isinstance(threat, str):
            continue
        # Several matches for one URL (one per threat type): keep the most severe, so the
        # reason shown is deterministic.
        if url not in found or rank.get(threat, 99) < rank.get(found[url], 99):
            found[url] = threat
    return found
