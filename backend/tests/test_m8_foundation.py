"""M8 foundation: the seams the feature agents build on.

Covers access (cookie rules, session invalidation), settings parsing, the email module, the
cache fold for disabled links, the hook module's surface and the nginx contract. Feature
behaviour (verification, TOTP, keys, reports, metrics) is tested by the agents that own it.
"""

import asyncio
import inspect
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import (
    RecordingSender,
    auth_headers,
    link_id,
    login_as,
    make_client,
    make_settings,
    register,
    session_token,
)
from sqlalchemy import select, update

from app import auth, crypto, email, observability, protect, service
from app.access import Principal, require_link_scope
from app.cache import CachedLink, _dump, link_key
from app.config import Settings
from app.models import ApiKey, Link, User
from app.ratelimit import MemoryRateLimiter
from app.schemas import RESERVED, LinkCreate

LINKS = "/api/v1/links"
ROOT = Path(__file__).resolve().parents[2]


# --- access: the cookie rules stay exactly as they were ----------------------------------

async def test_me_needs_a_cookie_and_csrf_header_only_on_mutations(client):
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    token = await register(client)
    # GET: the cookie alone is enough. POST: the custom header is required too.
    assert (await client.get("/api/v1/auth/me", headers=auth_headers(token, csrf=False))
            ).status_code == 200
    r = await client.post(LINKS, json={"url": "https://example.com/"},
                          headers=auth_headers(token, csrf=False))
    assert r.status_code == 403
    r = await client.post(LINKS, json={"url": "https://example.com/"},
                          headers=auth_headers(token))
    assert r.status_code == 201


async def test_cookie_session_is_not_accepted_as_a_bearer_credential(client):
    token = await register(client)
    # Foundation: Authorization is never read (agent B adds the key path to link routes).
    r = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


async def test_password_change_invalidates_older_sessions_but_not_the_same_second(client):
    token = await register(client)
    me = "/api/v1/auth/me"
    assert (await client.get(me, headers=auth_headers(token))).status_code == 200

    now = datetime.now(UTC)
    async with client.app.state.db.sessionmaker() as s:
        # A change in the same second the cookie was issued: the cookie re-issued by that
        # very request must survive (second-resolution floor comparison).
        await s.execute(update(User).values(password_changed_at=now))
        await s.commit()
    assert (await client.get(me, headers=auth_headers(token))).status_code == 200

    async with client.app.state.db.sessionmaker() as s:
        await s.execute(update(User).values(password_changed_at=now + timedelta(seconds=5)))
        await s.commit()
    assert (await client.get(me, headers=auth_headers(token))).status_code == 401

    # A cookie issued after the change works again.
    fresh = auth.create_token(1, client.app.state.ctx.settings.secret_key, 7)
    async with client.app.state.db.sessionmaker() as s:
        await s.execute(update(User).values(password_changed_at=now - timedelta(seconds=5)))
        await s.commit()
    assert (await client.get(me, headers=auth_headers(fresh))).status_code == 200


def test_decode_claims_returns_user_and_iat_and_decode_token_still_works():
    secret = "k" * 40
    token = auth.create_token(7, secret, 1)
    uid, iat = auth.decode_claims(token, secret)
    assert uid == 7 and abs(iat - int(datetime.now(UTC).timestamp())) <= 2
    assert auth.decode_token(token, secret) == 7
    assert auth.decode_claims("garbage", secret) is None
    assert auth.decode_claims(token, "x" * 40) is None


def test_principal_rate_key_and_via_key():
    user = User(id=5, email="a@example.com", password_hash="x")
    assert Principal(user).rate_key == "user:5" and not Principal(user).via_key
    key = ApiKey(id=9, user_id=5, name="k", prefix="p", key_hash="h", scopes="links:read")
    assert Principal(user, key).rate_key == "key:9" and Principal(user, key).via_key


def test_require_link_scope_rejects_unknown_scopes():
    require_link_scope("links:read")
    with pytest.raises(ValueError):
        require_link_scope("links:everything")


async def test_cookie_only_routes_and_stubs_are_wired(auth_client):
    # keys: a logged-in user gets past auth (422: no body; the stub was 501 before M8 B).
    assert (await auth_client.post("/api/v1/keys")).status_code == 422
    del auth_client.headers["Cookie"]
    assert (await auth_client.post("/api/v1/keys")).status_code == 401
    paths = (await auth_client.get("/openapi.json")).json()["paths"]
    assert "/api/v1/auth/login" in paths and "/api/v1/keys" in paths


# --- settings ----------------------------------------------------------------------------

def test_admin_email_set_is_stripped_lowercased_and_skips_blanks(tmp_path):
    s = make_settings(tmp_path, admin_emails=" Boss@Example.com, ,a@b.co ,,")
    assert s.admin_email_set == frozenset({"boss@example.com", "a@b.co"})
    assert make_settings(tmp_path).admin_email_set == frozenset()


def test_compose_style_blank_values_mean_unset(tmp_path):
    # docker compose passes `${X:-}` as an empty string for every unset variable.
    s = make_settings(
        tmp_path, resend_api_key="", metrics_token="  ", require_verified_email="",
        log_email_bodies="", email_from="", admin_emails="",
    )
    assert s.resend_api_key is None and s.metrics_token is None
    assert s.require_verified_email is None and s.log_email_bodies is False
    assert not s.email_configured


def test_email_configured_needs_both_key_and_from(tmp_path):
    assert not make_settings(tmp_path, resend_api_key="re_x").email_configured
    assert not make_settings(tmp_path, email_from="a <a@b.co>").email_configured
    both = make_settings(tmp_path, resend_api_key="re_x", email_from="a <a@b.co>")
    assert both.email_configured
    assert "re_x" not in repr(both)  # SecretStr


def test_new_settings_read_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_EMAILS", "x@y.zz")
    monkeypatch.setenv("TOTP_ISSUER", "Acme")
    monkeypatch.setenv("EMAIL_RATE_LIMIT_PER_HOUR", "9")
    s = Settings(secret_key="s" * 40, database_url=f"sqlite+aiosqlite:///{tmp_path}/e.db")
    assert (s.admin_email_set, s.totp_issuer, s.email_rate_limit_per_hour) == (
        frozenset({"x@y.zz"}), "Acme", 9,
    )


@pytest.mark.parametrize(
    ("setting", "delivers", "expected"),
    [(None, False, False), (None, True, True), (True, False, True), (False, True, False)],
)
async def test_verification_required_rule(tmp_path, setting, delivers, expected):
    sender = RecordingSender()
    sender.delivers = delivers
    s = make_settings(tmp_path, require_verified_email=setting)
    async with make_client(s, email=sender) as c:
        assert c.app.state.ctx.verification_required is expected
        token = await register(c, "v@example.com")
        me = await c.get("/api/v1/auth/me", headers=auth_headers(token))
        assert me.json()["verification_required"] is expected


async def test_default_clients_do_not_require_verification(client, strict_client):
    assert client.app.state.ctx.verification_required is False  # ConsoleSender
    assert strict_client.app.state.ctx.verification_required is True  # RecordingSender


# --- email -------------------------------------------------------------------------------

def test_build_escapes_everything_dynamic():
    evil = '<script>alert("x")</script>'
    msg = email.build("verify", "a@example.com", "Hi", [f"Hello {evil}"],
                      button=("Verify <b>", 'https://x.test/?a=1&b="2"'))
    assert "<script>" not in msg.html and "&lt;script&gt;" in msg.html
    assert "<b>" not in msg.html and "&quot;2&quot;" in msg.html
    assert evil in msg.text  # plain text is not HTML: no escaping, no markup either
    assert "https://x.test/" in msg.text and msg.kind == "verify" and msg.to == "a@example.com"


def test_link_url_uses_base_url_not_a_request_host(tmp_path):
    s = make_settings(tmp_path, base_url="https://sho.rt/")
    assert email.link_url(s, "/app/reset-password", token="a b") == (
        "https://sho.rt/app/reset-password?token=a+b"
    )
    assert email.link_url(s, "/app") == "https://sho.rt/app"


async def test_resend_sender_request_shape():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        sender = email.ResendSender("re_secret", "Shrt <no-reply@sho.rt>", http)
        assert sender.delivers
        await sender.send(email.build("reset", "u@example.com", "Subj", ["Body"]))
    [req] = seen
    assert (req.method, str(req.url)) == ("POST", "https://api.resend.com/emails")
    assert req.headers["authorization"] == "Bearer re_secret"
    body = json.loads(req.content)
    assert body["from"] == "Shrt <no-reply@sho.rt>" and body["to"] == ["u@example.com"]
    assert body["subject"] == "Subj" and body["text"] == "Body" and "<p" in body["html"]


async def test_resend_sender_raises_on_http_error():
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    sender = email.ResendSender("k", "a@b.co", http)
    with pytest.raises(httpx.HTTPStatusError):
        await sender.send(email.build("verify", "u@example.com", "S", ["B"]))


def test_make_sender_picks_resend_only_when_fully_configured(tmp_path, caplog):
    http = httpx.AsyncClient()
    assert isinstance(email.make_sender(make_settings(tmp_path), http), email.ConsoleSender)
    with caplog.at_level(logging.WARNING, logger="shrt.email"):
        only_key = make_settings(tmp_path, resend_api_key="re_x")
        assert isinstance(email.make_sender(only_key, http), email.ConsoleSender)
    assert "EMAIL_FROM" in caplog.text and "re_x" not in caplog.text
    full = make_settings(tmp_path, resend_api_key="re_x", email_from="a@b.co")
    assert isinstance(email.make_sender(full, http), email.ResendSender)


async def test_console_sender_never_logs_the_body_by_default(caplog):
    msg = email.build("reset", "victim@example.com", "Reset", ["secret-token-123"])
    with caplog.at_level(logging.INFO, logger="shrt.email"):
        await email.ConsoleSender().send(msg)
    assert "secret-token-123" not in caplog.text and "victim@example.com" not in caplog.text
    assert "kind=reset" in caplog.text and "to_domain=example.com" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="shrt.email"):
        await email.ConsoleSender(log_bodies=True).send(msg)
    assert "secret-token-123" in caplog.text


async def test_send_in_background_swallows_failures_and_reports_them(monkeypatch, caplog):
    failed: list[str] = []
    monkeypatch.setattr(observability, "email_failed", failed.append)

    class Broken:
        delivers = True

        async def send(self, msg):
            raise RuntimeError("smtp down for victim@example.com")

    from fastapi import BackgroundTasks

    tasks = BackgroundTasks()
    email.send_in_background(
        tasks, Broken(), email.build("verify", "victim@example.com", "S", ["B"])
    )
    with caplog.at_level(logging.WARNING, logger="shrt.email"):
        await tasks()  # must not raise
    assert failed == ["verify"]
    # the exception type is logged, never its text (which may carry the address)
    assert "RuntimeError" in caplog.text and "victim@example.com" not in caplog.text


async def test_recording_sender_helpers():
    sender = RecordingSender()
    msg = email.build("verify", "a@example.com", "S", ["x"], button=(
        "Go", "https://sho.rt/app/verify-email?token=abc_DEF-123"))
    await sender.send(msg)
    assert sender.last("verify") is msg and sender.token("verify") == "abc_DEF-123"
    with pytest.raises(AssertionError):
        sender.last("reset")


# --- crypto ------------------------------------------------------------------------------

def test_derive_key_is_per_purpose_and_deterministic():
    a = crypto.derive_key("secret", "totp-v1")
    assert len(a) == 32 and a == crypto.derive_key("secret", "totp-v1")
    assert a != crypto.derive_key("secret", "mfa-cookie-v1")
    assert a != crypto.derive_key("other", "totp-v1")


def test_encrypt_decrypt_and_rotation():
    token = crypto.encrypt_secret("key-one", "JBSWY3DPEHPK3PXP")
    assert "JBSWY3DP" not in token
    assert crypto.decrypt_secret("key-one", token) == "JBSWY3DPEHPK3PXP"
    assert crypto.decrypt_secret("key-two", token) is None  # rotated SECRET_KEY
    assert crypto.decrypt_secret("key-one", token[:-4] + "AAAA") is None  # tampered
    assert crypto.encrypt_secret("key-one", "x") != crypto.encrypt_secret("key-one", "x")


def test_hmac_hex_is_keyed_stable_and_purpose_separated():
    h = crypto.hmac_hex("k", "report-ip-v1", "203.0.113.7")
    assert len(h) == 64 and h == crypto.hmac_hex("k", "report-ip-v1", "203.0.113.7")
    assert h != crypto.hmac_hex("k2", "report-ip-v1", "203.0.113.7")
    assert h != crypto.hmac_hex("k", "other-purpose", "203.0.113.7")
    assert "203.0.113.7" not in h


# --- disabled links: the cache bit, SQL checks and the owner view -------------------------

async def _create(c, code, **extra):
    r = await c.post(LINKS, json={"url": f"https://example.com/{code}", "alias": code, **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def _disable(app, code, reason="spam"):
    async with app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == code).values(
            disabled_at=datetime.now(UTC), disabled_reason=reason))
        await s.commit()


async def _link(app, code) -> Link:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link).where(Link.code == code))


async def test_disabled_folds_into_the_cache_flag_with_the_same_json_shape(auth_client):
    await _create(auth_client, "dis1")
    await _disable(auth_client.app, "dis1")
    link = await _link(auth_client.app, "dis1")
    entry = service.cache_entry(link)
    assert entry.flagged is True and not entry.protected and not entry.limited
    # No new key was added to the stored value: the Go redirector refuses unknown keys.
    redis_json = json.loads(_dump(entry))
    assert set(redis_json) == {"u", "e", "id", "f", "p", "m"} and redis_json["f"] in (1, True)
    plain = service.cache_entry(Link(url="https://x.test", id=1, code="abc"))
    assert plain == CachedLink("https://x.test", None, 1, False, False, False)


async def test_disabled_link_serves_the_403_page_not_a_redirect(auth_client):
    await _create(auth_client, "dis2")
    await _disable(auth_client.app, "dis2")
    await auth_client.app.state.cache.delete(link_key("sho.rt", "dis2"))
    r = await auth_client.get("/dis2")
    assert r.status_code == 403 and "location" not in r.headers


async def test_link_out_reports_disabled_separately_from_flagged(auth_client):
    await _create(auth_client, "dis3")
    out = (await auth_client.get(f"{LINKS}/dis3")).json()
    assert (out["disabled"], out["disabled_reason"], out["flagged"]) == (False, None, False)
    await _disable(auth_client.app, "dis3", "phishing")
    out = (await auth_client.get(f"{LINKS}/dis3")).json()
    assert (out["disabled"], out["disabled_reason"], out["flagged"]) == (True, "phishing", False)


async def test_editing_the_url_keeps_a_link_disabled(auth_client):
    await _create(auth_client, "dis4")
    await _disable(auth_client.app, "dis4", "phishing")
    r = await auth_client.patch(f"{LINKS}/dis4", json={"url": "https://example.org/new"})
    assert r.status_code == 200
    assert (r.json()["disabled"], r.json()["disabled_reason"]) == (True, "phishing")
    link = await _link(auth_client.app, "dis4")
    assert link.disabled_at is not None and link.url == "https://example.org/new"
    # ...and the cache entry the PATCH wrote still says "not a plain link".
    entry = await auth_client.app.state.cache.get(link_key("sho.rt", "dis4"))
    assert entry.flagged is True


async def test_reserve_use_refuses_a_disabled_link(auth_client):
    await _create(auth_client, "dis5", max_clicks=3)
    app = auth_client.app
    lid = await link_id(app, "dis5")
    ctx = app.state.ctx
    assert await protect.reserve_use(ctx, lid) == "https://example.com/dis5"
    await _disable(app, "dis5")
    assert await protect.reserve_use(ctx, lid) is None
    assert (await _link(app, "dis5")).uses == 1  # the refused call spent nothing


async def test_unlock_refuses_a_disabled_link_even_with_a_stale_cache_entry(auth_client):
    await _create(auth_client, "dis6", password="pw12pw")
    app = auth_client.app
    assert await app.state.cache.get(link_key("sho.rt", "dis6"))  # cached as not-flagged
    await _disable(app, "dis6")  # behind the cache's back: the entry still says f=0
    r = await auth_client.post("/dis6", data={"password": "pw12pw"})
    # The stale-entry branch refreshes the cache and bounces to GET, which now shows 403.
    assert r.status_code == 303 and "location" in r.headers
    assert (await app.state.cache.get(link_key("sho.rt", "dis6"))).flagged is True
    assert (await auth_client.get("/dis6")).status_code == 403


# --- admin flag sync ---------------------------------------------------------------------

async def test_sync_admin_flag_promotes_and_demotes(tmp_path):
    settings = make_settings(tmp_path, admin_emails="boss@example.com")
    async with make_client(settings) as c:
        r = await c.post("/api/v1/auth/register",
                         json={"email": "Boss@Example.com", "password": "correct horse"})
        assert r.status_code == 201
        me = await c.get("/api/v1/auth/me", headers=auth_headers(session_token(r)))
        assert me.json()["is_admin"] is True  # promoted at register
        r = await c.post("/api/v1/auth/register",
                         json={"email": "pleb@example.com", "password": "correct horse"})
        assert r.status_code == 201

        # Removing the address from ADMIN_EMAILS demotes at the next login.
        c.app.state.ctx.settings.admin_emails = ""
        r = await c.post("/api/v1/auth/login",
                         json={"email": "boss@example.com", "password": "correct horse"})
        me = await c.get("/api/v1/auth/me", headers=auth_headers(session_token(r)))
        assert me.json()["is_admin"] is False


async def test_sync_admins_at_startup_is_authoritative_both_ways(tmp_path):
    first = make_settings(tmp_path, admin_emails="a@example.com,b@example.com")
    async with make_client(first) as c:
        for e in ("a@example.com", "b@example.com", "c@example.com"):
            await register(c, e)
        async with c.app.state.db.sessionmaker() as s:
            await s.execute(update(User).where(User.email == "c@example.com").values(
                is_admin=True))  # e.g. set by hand: not in the list, must be revoked
            await s.commit()

    second = make_settings(tmp_path, admin_emails=" B@example.com ")
    async with make_client(second) as c, c.app.state.db.sessionmaker() as s:
        # same database file, new startup
        rows = dict((await s.execute(select(User.email, User.is_admin))).all())
    assert rows == {"a@example.com": False, "b@example.com": True, "c@example.com": False}

    async with make_client(make_settings(tmp_path)) as c, c.app.state.db.sessionmaker() as s:
        # an empty list demotes everyone
        assert not any((await s.scalars(select(User.is_admin))).all())


# --- schemas -----------------------------------------------------------------------------

def test_metrics_is_a_reserved_alias():
    assert "metrics" in RESERVED
    with pytest.raises(ValueError, match="reserved"):
        LinkCreate(url="https://example.com", alias="metrics")


async def test_me_has_the_account_flags_but_register_and_login_keep_the_m7_shape(client):
    creds = {"email": "u@example.com", "password": "correct horse"}
    r = await client.post("/api/v1/auth/register", json=creds)
    assert set(r.json()) == {"id", "email", "created_at"}
    r2 = await client.post("/api/v1/auth/login", json=creds)
    assert set(r2.json()) == {"id", "email", "created_at"}
    me = (await client.get("/api/v1/auth/me", headers=auth_headers(session_token(r2)))).json()
    assert me["email_verified"] is False  # fresh user, verification not enforced
    assert (me["totp_enabled"], me["is_admin"], me["verification_required"]) == (
        False, False, False,
    )


# --- hooks and structure -----------------------------------------------------------------

HOOKS = {
    "install": ["app", "ctx"],
    "annotate": ["request", "fields"],
    "cache_lookup": ["request", "hit"],
    "redirect_outcome": ["request", "outcome"],
    "click_flush": ["batch_size", "lag_seconds"],
    "threat_scan": ["scanned", "flagged", "unflagged", "errors", "partial"],
    "email_failed": ["kind"],
    "observe_limiter": ["limiter", "name"],
}


@pytest.mark.parametrize("name", HOOKS)
def test_observability_exports_every_hook_with_its_frozen_signature(name):
    fn = getattr(observability, name)
    assert list(inspect.signature(fn).parameters) == HOOKS[name]


async def test_observability_stubs_are_harmless_no_ops(auth_client):
    from fastapi import Request

    request = Request({"type": "http", "headers": [], "method": "GET", "path": "/"})
    assert observability.annotate(request, user_id=1) is None
    assert observability.cache_lookup(request, True) is None
    assert observability.redirect_outcome(request, "redirect") is None
    assert observability.click_flush(3, None) is None
    assert observability.threat_scan(scanned=1, flagged=0, unflagged=0, errors=0,
                                     partial=False) is None
    assert observability.email_failed("verify") is None
    limiter = MemoryRateLimiter(1)
    wrapped = observability.observe_limiter(limiter, "links")  # M8 E: a counting wrapper
    assert wrapped.limit == 1  # attributes of the real limiter stay reachable
    assert await wrapped.allow("k") is True and await wrapped.allow("k") is False


async def test_hooks_are_called_from_the_redirect_path(auth_client, monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(observability, "cache_lookup", lambda r, hit: calls.append(("cache", hit)))
    monkeypatch.setattr(observability, "redirect_outcome",
                        lambda r, o: calls.append(("outcome", o)))
    flushed: list[tuple] = []
    monkeypatch.setattr(observability, "click_flush", lambda n, lag: flushed.append((n, lag)))
    await _create(auth_client, "hk1")
    await auth_client.app.state.cache.delete(link_key("sho.rt", "hk1"))
    assert (await auth_client.get("/hk1")).status_code == 302  # miss, then fill
    assert (await auth_client.get("/hk1")).status_code == 302  # hit
    assert (await auth_client.get("/nope123")).status_code == 404
    assert calls == [("cache", False), ("outcome", "redirect"), ("cache", True),
                     ("outcome", "redirect"), ("cache", False), ("outcome", "404")]


async def test_click_flush_hook_reports_batch_size_and_lag(tmp_path, monkeypatch):
    got: list[tuple] = []
    monkeypatch.setattr(observability, "click_flush", lambda n, lag: got.append((n, lag)))
    async with make_client(make_settings(tmp_path, click_mode="direct")) as c:
        await login_as(c)
        await _create(c, "hk2")
        await c.get("/hk2")
        for _ in range(50):  # direct mode writes after the response, in a background task
            if got:
                break
            await asyncio.sleep(0.05)
    assert got and got[0][0] == 1 and 0.0 <= got[0][1] < 5.0


async def test_threat_scan_hook_gets_the_run_summary(auth_client, monkeypatch):
    from app import threats

    got: list[dict] = []
    monkeypatch.setattr(observability, "threat_scan", lambda **kw: got.append(kw))
    await _create(auth_client, "hk3")
    summary = await threats.refresh_and_rescan(auth_client.app.state.ctx)
    assert got == [{
        "scanned": summary["scanned"], "flagged": 0, "unflagged": 0,
        "errors": len(summary["errors"]), "partial": False,
    }]
    assert summary["scanned"] >= 1


async def test_flagged_response_reports_a_403_outcome(auth_client, monkeypatch):
    outcomes: list[str] = []
    monkeypatch.setattr(observability, "redirect_outcome", lambda r, o: outcomes.append(o))
    await _create(auth_client, "hk4")
    await _disable(auth_client.app, "hk4")
    await auth_client.app.state.cache.delete(link_key("sho.rt", "hk4"))
    assert (await auth_client.get("/hk4")).status_code == 403
    assert outcomes == ["403"]


async def test_limiters_are_in_the_context_with_hourly_windows(client):
    ctx = client.app.state.ctx
    assert ctx.email_limiter.window == 3600 and ctx.report_limiter.window == 3600
    assert ctx.email_limiter.limit == 5 and ctx.report_limiter.limit == 10


async def test_cache_link_lives_in_resolve_and_writes_a_set(auth_client):
    from app import resolve

    await _create(auth_client, "hk5")
    app = auth_client.app
    await _disable(app, "hk5")  # the cache still has the pre-disable entry
    assert (await app.state.cache.get(link_key("sho.rt", "hk5"))).flagged is False
    await resolve.cache_link(app.state.ctx, await _link(app, "hk5"))
    assert (await app.state.cache.get(link_key("sho.rt", "hk5"))).flagged is True


# --- nginx and compose contract ----------------------------------------------------------

def test_nginx_has_the_metrics_location_and_request_id_plumbing():
    conf = (ROOT / "frontend" / "nginx.conf").read_text()
    assert "location = /metrics" in conf and "proxy_pass http://api" in conf
    assert "map $http_x_request_id $req_id" in conf
    assert "proxy_set_header X-Request-ID $req_id;" in conf
    # the map is at the top level (http context via conf.d), not inside `server`
    assert conf.index("map $http_x_request_id") < conf.index("server {")


def test_compose_passes_every_new_setting_through():
    compose = (ROOT / "docker-compose.yml").read_text()
    for name in ("RESEND_API_KEY", "EMAIL_FROM", "REQUIRE_VERIFIED_EMAIL", "LOG_EMAIL_BODIES",
                 "ADMIN_EMAILS", "METRICS_TOKEN", "LOG_LEVEL", "TOTP_ISSUER"):
        assert f"{name}: ${{{name}:-" in compose, name
