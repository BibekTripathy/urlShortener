"""M7 shared foundation: the new link fields, their persistence, and the redirect gate order.

Feature-specific behaviour (the unlock form, use reservation, feeds, Vercel) is tested by
each feature's own test file; this file pins down what every feature builds on."""

from datetime import UTC, datetime

from conftest import link_id
from sqlalchemy import select, update

from app.cache import CachedLink, link_key
from app.models import Link

LINKS = "/api/v1/links"


async def _link(app, code: str) -> Link:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link).where(Link.id == await link_id(app, code)))


async def test_new_fields_default_on_a_plain_link(auth_client):
    r = await auth_client.post(LINKS, json={"url": "https://example.com/"})
    assert r.status_code == 201
    body = r.json()
    assert (body["has_password"], body["max_clicks"], body["uses"]) == (False, None, 0)
    assert (body["flagged"], body["flag_reason"]) == (False, None)
    assert "password" not in body and "password_hash" not in body


async def test_password_is_stored_as_argon2_hash_only(auth_client):
    r = await auth_client.post(
        LINKS, json={"url": "https://example.com/", "alias": "secret", "password": "open sesame"}
    )
    assert r.status_code == 201, r.text
    assert r.json()["has_password"] is True
    link = await _link(auth_client.app, "secret")
    assert link.password_hash.startswith("$argon2")
    assert "open sesame" not in link.password_hash


async def test_password_and_max_clicks_bounds(auth_client):
    for bad in ({"password": "abc"}, {"password": "1234567"}, {"password": "x" * 129},
                {"max_clicks": 0}, {"max_clicks": 1_000_001}):
        r = await auth_client.post(LINKS, json={"url": "https://example.com/", **bad})
        assert r.status_code == 422, bad
    ok = {"url": "https://example.com/", "password": "abcd1234", "max_clicks": 1_000_000}
    assert (await auth_client.post(LINKS, json=ok)).status_code == 201


async def test_patch_sets_and_removes_password_and_limit(auth_client):
    await auth_client.post(LINKS, json={"url": "https://example.com/", "alias": "gated"})
    r = await auth_client.patch(f"{LINKS}/gated", json={"password": "letmein1", "max_clicks": 5})
    assert r.status_code == 200, r.text
    assert (r.json()["has_password"], r.json()["max_clicks"]) == (True, 5)

    # Omitted fields stay unchanged...
    r = await auth_client.patch(f"{LINKS}/gated", json={"url": "https://example.org/"})
    assert (r.json()["has_password"], r.json()["max_clicks"]) == (True, 5)
    # ...and null removes.
    r = await auth_client.patch(f"{LINKS}/gated", json={"password": None, "max_clicks": None})
    assert (r.json()["has_password"], r.json()["max_clicks"]) == (False, None)
    assert (await _link(auth_client.app, "gated")).password_hash is None


async def test_patch_requires_csrf_for_new_fields(auth_client):
    await auth_client.post(LINKS, json={"url": "https://example.com/", "alias": "csrf1"})
    del auth_client.headers["X-Requested-With"]
    r = await auth_client.patch(f"{LINKS}/csrf1", json={"password": None})
    assert r.status_code == 403


async def test_editing_url_clears_flag(auth_client):
    await auth_client.post(LINKS, json={"url": "https://example.com/", "alias": "flg"})
    async with auth_client.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "flg").values(
            flagged_at=datetime.now(UTC), flag_reason="URLhaus: malware_download"))
        await s.commit()
    r = await auth_client.get(f"{LINKS}/flg")
    assert (r.json()["flagged"], r.json()["flag_reason"]) == (True, "URLhaus: malware_download")

    r = await auth_client.patch(f"{LINKS}/flg", json={"expires_at": None})
    assert r.json()["flagged"] is True  # unrelated edits keep the flag
    r = await auth_client.patch(f"{LINKS}/flg", json={"url": "https://example.org/clean"})
    assert (r.json()["flagged"], r.json()["flag_reason"]) == (False, None)


async def test_cache_entry_carries_flags(auth_client):
    body = {"url": "https://example.com/", "alias": "both", "password": "pw12pw12", "max_clicks": 2}
    await auth_client.post(LINKS, json=body)
    entry = await auth_client.app.state.cache.get(link_key("sho.rt", "both"))
    assert entry == CachedLink("https://example.com/", None, entry.link_id,
                               flagged=False, protected=True, limited=True)


async def test_flagged_link_is_never_redirected(auth_client):
    await auth_client.post(LINKS, json={"url": "https://example.com/", "alias": "bad"})
    async with auth_client.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "bad").values(
            flagged_at=datetime.now(UTC), flag_reason="test"))
        await s.commit()
    await auth_client.app.state.cache.delete(link_key("sho.rt", "bad"))
    r = await auth_client.get("/bad")
    assert r.status_code == 403
    assert "location" not in r.headers


async def test_flag_beats_password(auth_client):
    # A flagged target is disabled for everyone: knowing the password must not help.
    body = {"url": "https://example.com/", "alias": "flp", "password": "pw12pw12"}
    await auth_client.post(LINKS, json=body)
    async with auth_client.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "flp").values(
            flagged_at=datetime.now(UTC), flag_reason="test"))
        await s.commit()
    await auth_client.app.state.cache.delete(link_key("sho.rt", "flp"))
    r = await auth_client.get("/flp")
    assert r.status_code == 403 and "location" not in r.headers


async def test_protected_link_never_redirects_without_unlock(auth_client):
    # Whatever protect.py serves on GET, it never sends the visitor to the target.
    body = {"url": "https://example.com/", "alias": "pwd", "password": "pw12pw12"}
    assert (await auth_client.post(LINKS, json=body)).status_code == 201
    r = await auth_client.get("/pwd")
    assert r.status_code not in (301, 302, 303, 307, 308)
    assert "location" not in r.headers


async def test_ctx_is_shared_with_routers(auth_client):
    ctx = auth_client.app.state.ctx
    assert ctx.cache is auth_client.app.state.cache
    assert ctx.primary_domain_id == auth_client.app.state.primary_domain_id
    assert ctx.primary_hosts == {"sho.rt"}


async def test_drain_skips_malformed_events_and_ignores_extra_keys():
    # Since M7 the Go redirector writes to the same list. One bad event must not lose the
    # batch (the keys are already deleted when parsing starts), and extra keys are ignored.
    from fakeredis import FakeAsyncRedis

    from app.clicks import EVENTS, PENDING, ClickEvent, RedisClickBuffer

    r = FakeAsyncRedis()
    buf = RedisClickBuffer(r)
    await buf.record(ClickEvent(link_id=1, ts=1.0, device="desktop"))
    await r.rpush(EVENTS, b"not json", b'{"ts": 2.0}', b'{"link_id": "7"}',
                  b'{"link_id": 2, "ts": 3.0, "device": "mobile", "extra": "ignored"}')
    await r.hincrby(PENDING, "2", 1)
    batch = await buf.drain()
    assert [e.link_id for e in batch.events] == [1, 2]
    assert batch.counts == {1: 1, 2: 1}
    assert await r.exists(EVENTS, PENDING) == 0


async def test_same_url_edit_keeps_flag(auth_client):
    # Re-sending the current URL must not clear a flag: the threat check may have failed
    # open this time, so "it passed" proves nothing.
    await auth_client.post(LINKS, json={"url": "https://example.com/", "alias": "keep"})
    async with auth_client.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "keep").values(
            flagged_at=datetime.now(UTC), flag_reason="URLhaus: malware_download"))
        await s.commit()
    r = await auth_client.patch(f"{LINKS}/keep", json={"url": "https://example.com/"})
    assert r.json()["flagged"] is True


def test_html_page_escapes_and_locks_down():
    from app.pages import CSP, esc, html_page

    r = html_page(403, "<x>", f"<p>{esc('<script>alert(1)</script>')}</p>")
    body = r.body.decode()
    assert "<script>" not in body and "&lt;script&gt;" in body and "<title>&lt;x&gt;" in body
    assert r.headers["content-security-policy"] == CSP
    assert "form-action" not in CSP  # would block the unlock form's 303 in Chrome
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-robots-tag"] == "noindex"


def test_blank_secrets_are_unset(tmp_path):
    from conftest import make_settings

    s = make_settings(tmp_path, cron_secret="", vercel_api_token=" ", vercel_project_id="")
    assert (s.cron_secret, s.vercel_api_token, s.vercel_project_id) == (None, None, None)
    s = make_settings(tmp_path, cron_secret="shh")
    assert "shh" not in repr(s) and s.cron_secret.get_secret_value() == "shh"
