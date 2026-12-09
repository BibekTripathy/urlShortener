"""Every API 429 tells the client how long to back off (`Retry-After`, whole seconds).

The value is the limiter's full window: a safe upper bound for a sliding window."""

from conftest import PASSWORD, login_as, make_client, make_settings

LOGIN = "/api/v1/auth/login"
FORGOT = "/api/v1/auth/forgot-password"
REPORTS = "/api/v1/reports"
LINKS = "/api/v1/links"


def retry_after(r) -> int:
    assert r.status_code == 429, r.text
    value = r.headers["retry-after"]
    assert value.isdigit() and int(value) > 0  # a positive integer, not "60.0"
    return int(value)


async def test_link_create_429_carries_retry_after(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=1)) as c:
        await login_as(c)
        body = {"url": "https://example.com/a"}
        assert (await c.post(LINKS, json=body)).status_code == 201
        assert retry_after(await c.post(LINKS, json=body)) == 60  # per-minute limiter


async def test_key_create_429_carries_retry_after(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=1)) as c:
        await login_as(c)
        key = {"name": "k", "scopes": ["links:read"]}
        assert (await c.post("/api/v1/keys", json=key)).status_code == 201
        assert retry_after(await c.post("/api/v1/keys", json=key)) == 60


async def test_login_429_carries_retry_after(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=1)) as c:
        creds = {"email": "nobody@example.com", "password": PASSWORD}
        assert (await c.post(LOGIN, json=creds)).status_code == 401
        assert retry_after(await c.post(LOGIN, json=creds)) == 60


async def test_forgot_password_429_carries_the_hourly_window(tmp_path):
    async with make_client(make_settings(tmp_path, email_rate_limit_per_hour=1)) as c:
        body = {"email": "someone@example.com"}
        assert (await c.post(FORGOT, json=body)).status_code in (200, 202)
        assert retry_after(await c.post(FORGOT, json=body)) == 3600


async def test_report_429_carries_the_hourly_window(tmp_path):
    async with make_client(make_settings(tmp_path, report_rate_limit_per_hour=1)) as c:
        body = {"short_url": "http://sho.rt/abc", "category": "phishing"}
        assert (await c.post(REPORTS, json=body)).status_code == 202
        assert retry_after(await c.post(REPORTS, json=body)) == 3600
