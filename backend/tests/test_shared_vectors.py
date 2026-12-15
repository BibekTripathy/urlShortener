"""M7 C: the shared test vectors in testdata/ against the REAL Python functions.

The Go redirector (redirector/) answers cached redirects itself, so the parts of a redirect
it reimplements must behave exactly like the Python code: Host normalisation (picks the cache
entry), ?src= and Referer parsing and user-agent buckets (end up in the clicks table), the
Location header, the l2: cache format and the click event JSON. `go test` runs the same files
against the Go code; if either side changes alone, one of the two suites fails.

Strings in redirect_vectors.json stand for raw header / query bytes, one byte per character:
they are encoded as latin-1 here, which Starlette decodes back to the same text.

reserved_aliases.json is shared with the frontend (vitest) rather than Go.
"""

import json
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest
from starlette.requests import Request

from app import clicks
from app.cache import PREFIX, CachedLink, _dump, _load, link_key
from app.clicks import ClickEvent, click_event
from app.domains import request_host
from app.resolve import redirect_to
from app.schemas import ALIAS_RE, RESERVED
from app.service import LinkError, is_expired, validate_url
from app.useragent import parse_ua

TESTDATA = Path(__file__).resolve().parents[2] / "testdata"
UA = json.loads((TESTDATA / "useragent_vectors.json").read_text())["vectors"]
RV = json.loads((TESTDATA / "redirect_vectors.json").read_text())


def _ids(rows, key="name"):
    return [f"{i}-{r.get(key) or ''}"[:60] for i, r in enumerate(rows)]


def _skip_before_314(row) -> None:
    # Python 3.14 tightened urlsplit (IPvFuture hosts must start with a lower-case "v"). The
    # Docker API runs 3.14 and the Go port follows it; older interpreters differ on these rows.
    if row.get("py314") and sys.version_info < (3, 14):
        pytest.skip("Python < 3.14 accepts a capital V in IPvFuture hosts")


def test_vector_files_are_not_empty():
    assert len(UA) >= 50
    assert all(len(RV[k]) >= 2 for k in ("host", "click", "location", "cache", "event"))


@pytest.mark.parametrize("v", UA, ids=_ids(UA))
def test_user_agent(v):
    assert tuple(parse_ua(v["ua"])) == (v["device"], v["browser"], v["os"])


@pytest.mark.parametrize("v", RV["short_codes"], ids=_ids(RV["short_codes"], "code"))
def test_short_code_shape(v):
    """ALIAS_RE (the request-path check in resolve.py and the alias rule in schemas.py) is the
    mirror of Go's isShortCode. Reserved words are a separate, Python-only rule: not covered."""
    assert bool(ALIAS_RE.fullmatch(v["code"])) is v["valid"]


@pytest.mark.parametrize("v", RV["redis_keys"]["link_keys"], ids=_ids(RV["redis_keys"]["link_keys"], "key"))
def test_link_cache_key(v):
    assert PREFIX + link_key(v["host"], v["code"]) == v["key"]


def test_click_buffer_keys():
    assert clicks.EVENTS == RV["redis_keys"]["click_events"]
    assert clicks.PENDING == RV["redis_keys"]["click_pending"]


@pytest.mark.parametrize("v", RV["host"], ids=_ids(RV["host"], "raw"))
def test_request_host(v):
    _skip_before_314(v)
    assert request_host(v["raw"]) == v["host"]


def _request(query: str, referer: str | None) -> Request:
    headers = [] if referer is None else [(b"referer", referer.encode("latin-1"))]
    return Request({"type": "http", "method": "GET", "path": "/abc", "headers": headers,
                    "query_string": query.encode("latin-1")})


@pytest.mark.parametrize("v", RV["click"], ids=_ids(RV["click"]))
def test_click_source_and_referrer(v):
    _skip_before_314(v)
    event = click_event(1, _request(v["query"], v["referer"]))
    assert (event.source, event.referrer_host) == (v["source"], v["referrer_host"])


@pytest.mark.parametrize("v", RV["location"], ids=_ids(RV["location"], "url"))
def test_location_header(v):
    """redirect_to is what GET /{code} returns: Starlette's RedirectResponse quoting."""
    r = redirect_to(v["url"])
    assert (r.status_code, r.headers["location"], r.headers["cache-control"]) == (
        302, v["location"], "no-store")


@pytest.mark.parametrize("v", RV["cache"], ids=_ids(RV["cache"]))
def test_cache_contract(v):
    """Go may serve only what Python would also answer with a plain 302 from the cache.
    The converse is deliberately not required: Go fails closed (proxies) on entries it does
    not fully understand, e.g. a missing or null flag, or an unknown key."""
    if dumped := v.get("dump"):
        exp = dumped["expires_at"]
        link = CachedLink(dumped["url"], datetime.fromtimestamp(exp, UTC) if exp else None,
                          dumped["link_id"], dumped["flagged"], dumped["protected"],
                          dumped["limited"])
        assert _dump(link) == v["raw"]  # these rows are exactly what Python writes
    if v["fast_path"]:
        entry = _load(v["raw"])
        assert entry is not None and entry.url is not None and entry.link_id is not None
        assert not is_expired(entry.expires_at) and entry.plain


@pytest.mark.parametrize("v", RV["event"], ids=_ids(RV["event"], "json"))
def test_click_event_wire_format(v):
    """The Go redirector RPUSHes this JSON; the Python flusher must read it back unchanged."""
    fields = {k: v[k] for k in ("link_id", "ts", "device", "browser", "os", "referrer_host",
                                "source")}
    assert ClickEvent(**fields).dumps() == v["json"]
    assert ClickEvent.loads(v["json"]) == ClickEvent(**fields)


def test_python_whitespace_list():
    """Go's isPySpace is checked against this list for every code point."""
    assert RV["python_whitespace"] == [c for c in range(0x110000) if chr(c).isspace()]


def test_latin1_text_never_trips_the_nfkc_netloc_check():
    """urlsplit's _checknetloc rejects a netloc whose NFKC form contains one of "/?#@:".
    Headers reach Python as latin-1 text, and no latin-1 character normalises to those, so
    the check can never fire on a Host or Referer; the Go port relies on that and skips it."""
    for code in range(0x80, 0x100):
        normalized = unicodedata.normalize("NFKC", chr(code))
        assert not any(c in normalized for c in "/?#@:"), hex(code)


# --- reserved aliases: shared with frontend/src/bulk.ts (checked by bulk.test.ts) ---

def test_reserved_aliases_match_the_shared_list():
    """schemas.RESERVED and the frontend's copy must both equal this list. The file is kept
    sorted and without duplicates so that diffs stay small."""
    reserved = json.loads((TESTDATA / "reserved_aliases.json").read_text())["reserved"]
    # Both validators compare alias.lower() against this list, so an entry with capitals
    # would never match.
    assert all(a == a.lower() for a in reserved)
    assert reserved == sorted(reserved)
    assert len(reserved) == len(set(reserved))
    assert RESERVED == set(reserved)


# --- target URL vectors: shared with frontend/src/bulk.ts (checked by bulk.test.ts) ---

TARGETS = json.loads((TESTDATA / "target_url_vectors.json").read_text())["vectors"]
TARGET_MESSAGES = {
    "userinfo": "url must not contain a username or password",
    "local": "url must not point to a local or private address",
    "invalid": "url must be an absolute http(s) URL",
}


def test_target_vectors_cover_every_reason():
    assert len(TARGETS) >= 40
    assert {v.get("reason") for v in TARGETS} == {None, *TARGET_MESSAGES}


@pytest.mark.parametrize("v", TARGETS, ids=_ids(TARGETS, "url"))
def test_target_url(v):
    try:
        validate_url(v["url"], 2048, "s.bibektripathy.com")
    except LinkError as e:
        assert not v["ok"], f"{v['url']} was rejected: {e.detail}"
        assert (e.status, e.detail) == (422, TARGET_MESSAGES[v["reason"]])
    else:
        assert v["ok"], f"{v['url']} should have been rejected"
