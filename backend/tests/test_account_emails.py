"""The account emails: links, escaping and failure handling."""

import httpx
from conftest import make_client, make_settings, register

from app import account_emails
from app.email import ResendSender


def test_links_are_built_from_base_url_with_the_token(tmp_path):
    settings = make_settings(tmp_path, base_url="https://s.example.org")
    verify = account_emails.verify_email(settings, "a@example.com", "tok-1")
    reset = account_emails.reset_email(settings, "a@example.com", "tok-2")
    assert "https://s.example.org/app/verify-email?token=tok-1" in verify.text
    assert "https://s.example.org/app/reset-password?token=tok-2" in reset.html
    assert verify.kind == "verify" and reset.kind == "reset"


def test_expiry_wording_matches_the_constants(tmp_path):
    settings = make_settings(tmp_path)
    assert "24 hours" in account_emails.verify_email(settings, "a@example.com", "t").text
    assert "30 minutes" in account_emails.reset_email(settings, "a@example.com", "t").text


def test_everything_dynamic_is_html_escaped(tmp_path):
    settings = make_settings(tmp_path)
    evil = "<script>x</script>@example.com"
    for msg in (
        account_emails.verify_email(settings, evil, "t&<b>"),
        account_emails.reset_email(settings, evil, "t&<b>"),
        account_emails.password_changed_email(evil),
        account_emails.totp_enabled_email(evil),
        account_emails.totp_disabled_email(evil),
    ):
        assert "<script>" not in msg.html and "<b>" not in msg.html
    assert "t%26%3Cb%3E" in account_emails.verify_email(settings, "a@example.com", "t&<b>").html


def test_notice_kinds():
    assert account_emails.password_changed_email("a@b.co").kind == "password_changed"
    assert account_emails.totp_enabled_email("a@b.co").kind == "2fa_enabled"
    assert account_emails.totp_disabled_email("a@b.co").kind == "2fa_disabled"


async def test_a_failing_sender_never_changes_the_register_response(tmp_path, caplog):
    class Boom:
        delivers = True

        async def send(self, msg):
            raise RuntimeError("provider down: secret-detail")

    async with make_client(make_settings(tmp_path), email=Boom()) as c:
        await register(c)  # asserts 201
    assert "secret-detail" not in caplog.text  # only the exception type is logged


async def test_resend_sender_failure_is_swallowed_end_to_end(tmp_path):
    """Real ResendSender against a provider that answers 500."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))

    async def no_sleep(_delay: float) -> None:  # the retries must not really wait
        pass

    sender = ResendSender("key", "Shrt <no-reply@example.org>", http, sleep=no_sleep)
    async with make_client(make_settings(tmp_path), email=sender) as c:
        r = await c.post("/api/v1/auth/forgot-password", json={"email": "x@example.com"})
        assert r.status_code == 202
