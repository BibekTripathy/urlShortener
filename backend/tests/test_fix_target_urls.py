"""Bug 3: link targets with userinfo (deceptive host) or a local/private host are refused on
create, bulk create and PATCH. Cases come from testdata/target_url_vectors.json (shared with
the frontend's Bulk preview)."""

import json
from pathlib import Path

import pytest
from conftest import login_as, make_client, make_settings
from test_domains import FakeResolver, verified_domain

LINKS = "/api/v1/links"
BULK = "/api/v1/links/bulk"
VECTORS = json.loads(
    (Path(__file__).resolve().parents[2] / "testdata" / "target_url_vectors.json").read_text()
)["vectors"]
MESSAGES = {
    "userinfo": "url must not contain a username or password",
    "local": "url must not point to a local or private address",
    "invalid": "url must be an absolute http(s) URL",
}
REJECTED = [v for v in VECTORS if not v["ok"]]
ALLOWED = [v for v in VECTORS if v["ok"]]
IDS = [f"{i}-{v['url']}"[:70] for i, v in enumerate(VECTORS)]
REJECTED_IDS = [f"{i}-{v['url']}"[:70] for i, v in enumerate(REJECTED)]


@pytest.mark.parametrize("v", REJECTED, ids=REJECTED_IDS)
async def test_create_rejects(auth_client, v):
    r = await auth_client.post(LINKS, json={"url": v["url"]})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == MESSAGES[v["reason"]]


@pytest.mark.parametrize("v", ALLOWED, ids=[f"{i}-{v['url']}"[:70] for i, v in enumerate(ALLOWED)])
async def test_create_allows(auth_client, v):
    r = await auth_client.post(LINKS, json={"url": v["url"]})
    assert r.status_code == 201, r.text


async def test_bulk_rejects_per_row_and_still_creates_the_rest(auth_client):
    for start in range(0, len(REJECTED), 40):  # the bulk endpoint takes at most 100 items
        bad = REJECTED[start:start + 40]
        items = [{"url": f"https://ok.example/first{start}"}]
        items += [{"url": v["url"]} for v in bad]
        items += [{"url": f"https://ok.example/last{start}"}]
        r = await auth_client.post(BULK, json={"items": items})
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["created"], body["failed"]) == (2, len(bad))
        results = body["results"]
        assert results[0]["ok"] and results[-1]["ok"]
        for v, res in zip(bad, results[1:-1], strict=True):
            assert not res["ok"], v
            assert (res["error"]["status"], res["error"]["detail"]) == (422, MESSAGES[v["reason"]])


@pytest.mark.parametrize("v", REJECTED, ids=REJECTED_IDS)
async def test_patch_rejects_and_leaves_link_unchanged(auth_client, v):
    code = (await auth_client.post(LINKS, json={"url": "https://before.example/x"})).json()["code"]
    r = await auth_client.patch(f"{LINKS}/{code}", json={"url": v["url"]})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == MESSAGES[v["reason"]]
    got = (await auth_client.get(f"{LINKS}/{code}")).json()
    assert got["url"] == "https://before.example/x"


async def test_patch_to_a_public_url_still_works(auth_client):
    code = (await auth_client.post(LINKS, json={"url": "https://before.example/x"})).json()["code"]
    r = await auth_client.patch(f"{LINKS}/{code}", json={"url": "https://8.8.8.8/dns"})
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://8.8.8.8/dns"


# The service's own host (the test app's BASE_URL is http://sho.rt) in spellings a browser maps
# back to it: shortening these would be a redirect loop.
OWN_HOST_SPELLINGS = [
    "http://sho­.rt/x",
    "http://sho。rt/x",
    "http://sho．rt/x",
    "http://sho.rt⁤/x",
    "http://sho󠄀.rt/x",
    "http://sh%6f.rt/x",
    "http://SHO.RT./x",
    "http://ｓｈｏ.ｒｔ/x",
]
LOOP_MESSAGE = "cannot shorten links to this service"


@pytest.mark.parametrize("url", OWN_HOST_SPELLINGS)
async def test_own_host_spellings_are_a_loop_on_create(auth_client, url):
    r = await auth_client.post(LINKS, json={"url": url})
    assert (r.status_code, r.json()["detail"]) == (422, LOOP_MESSAGE)


async def test_own_host_spellings_are_a_loop_in_bulk_and_patch(auth_client):
    r = await auth_client.post(BULK, json={"items": [{"url": u} for u in OWN_HOST_SPELLINGS]})
    assert r.status_code == 200, r.text
    assert r.json()["failed"] == len(OWN_HOST_SPELLINGS)
    assert {x["error"]["detail"] for x in r.json()["results"]} == {LOOP_MESSAGE}
    code = (await auth_client.post(LINKS, json={"url": "https://before.example/x"})).json()["code"]
    for url in OWN_HOST_SPELLINGS:
        r = await auth_client.patch(f"{LINKS}/{code}", json={"url": url})
        assert (r.status_code, r.json()["detail"]) == (422, LOOP_MESSAGE), url
    assert (await auth_client.get(f"{LINKS}/{code}")).json()["url"] == "https://before.example/x"


async def test_hosts_that_only_contain_the_own_host_are_fine(auth_client):
    for url in ("https://sho.rt.example.com/x", "https://xsho.rt/x", "https://sho.rtx/x"):
        assert (await auth_client.post(LINKS, json={"url": url})).status_code == 201, url


# --- own hosts are compared in IDNA (UTS46) form, like a browser resolves them ---------------

async def test_unicode_spelling_of_a_punycode_custom_domain_is_a_loop(auth_client):
    dns = FakeResolver()
    auth_client.app.state.resolver = dns
    await verified_domain(auth_client, dns, "xn--bcher-kva.example")
    for url in ("https://b\u00fccher.example/x", "https://B\u00dcCHER.example/x",
                "https://xn--bcher-kva.example/x", "https://b\u00fc\u00adcher.example/x"):
        r = await auth_client.post(LINKS, json={"url": url})
        assert (r.status_code, r.json()["detail"]) == (422, LOOP_MESSAGE), url
    assert (await auth_client.post(LINKS, json={"url": "https://bucher.example/x"})).status_code == 201


async def test_punycode_spelling_of_a_unicode_own_host_is_a_loop(tmp_path):
    async with make_client(make_settings(tmp_path, base_url="https://b\u00fccher.example")) as c:
        await login_as(c)
        for url in ("https://xn--bcher-kva.example/x", "https://b\u00fccher.example/x"):
            r = await c.post(LINKS, json={"url": url})
            assert (r.status_code, r.json()["detail"]) == (422, LOOP_MESSAGE), url


async def test_sharp_s_is_not_the_double_s_host(tmp_path):
    """Casefolding would turn straße into strasse; browsers resolve it to xn--strae-oqa."""
    async with make_client(make_settings(tmp_path, base_url="https://strasse.example")) as c:
        await login_as(c)
        for url in ("https://stra\u00dfe.example/", "https://\u03c3\u03c2.example/"):
            assert (await c.post(LINKS, json={"url": url})).status_code == 201, url
        r = await c.post(LINKS, json={"url": "https://STRASSE.example/"})
        assert (r.status_code, r.json()["detail"]) == (422, LOOP_MESSAGE)
