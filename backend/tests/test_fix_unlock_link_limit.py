"""Bug 2: unlock attempts are also charged to a GLOBAL per-link bucket, so many client
addresses cannot brute-force one (possibly 4-character) link password together."""

from conftest import login_as, make_client, make_settings
from httpx import ASGITransport, AsyncClient

LINKS = "/api/v1/links"
PW = "s3cret pass"
LIMIT = 30


async def create(c, alias: str) -> None:
    r = await c.post(LINKS, json={"url": f"https://example.com/{alias}", "alias": alias,
                                  "password": PW})
    assert r.status_code == 201, r.text


def from_ip(app, ip: str) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, client=(ip, 4000)), base_url="http://sho.rt"
    )


async def guess(app, code: str, ip: str, password: str = "wrong guess"):
    async with from_ip(app, ip) as c:
        return await c.post(f"/{code}", data={"password": password})


async def exhaust(app, code: str) -> None:
    for i in range(LIMIT):
        assert (await guess(app, code, f"198.51.100.{i + 1}")).status_code == 401


async def test_many_ips_share_one_per_link_budget(tmp_path):
    async with make_client(make_settings(tmp_path)) as c:
        await login_as(c)
        await create(c, "victim")
        await create(c, "other")
        await exhaust(c.app, "victim")
        r = await guess(c.app, "victim", "203.0.113.200")  # the 31st, from a fresh IP
        assert r.status_code == 429
        assert "Too many attempts" in r.text
        assert r.headers["retry-after"] == "60"
        # A different link is unaffected.
        assert (await guess(c.app, "other", "203.0.113.200", PW)).status_code == 303


async def test_correct_password_is_refused_while_the_link_bucket_is_spent(tmp_path):
    # Intended trade-off: like the per-IP bucket, the link bucket is charged before
    # verifying, so even the right password waits out the minute.
    async with make_client(make_settings(tmp_path)) as c:
        await login_as(c)
        await create(c, "victim")
        await exhaust(c.app, "victim")
        r = await guess(c.app, "victim", "203.0.113.201", PW)
        assert r.status_code == 429
        assert "location" not in r.headers


async def test_per_ip_limit_still_triggers_on_its_own(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=3)) as c:
        await login_as(c)
        await create(c, "solo")
        for _ in range(3):
            assert (await guess(c.app, "solo", "203.0.113.7")).status_code == 401
        assert (await guess(c.app, "solo", "203.0.113.7")).status_code == 429
        # Well under the link budget, so another address is still served.
        assert (await guess(c.app, "solo", "203.0.113.8", PW)).status_code == 303


async def test_the_link_limit_is_configurable(tmp_path):
    async with make_client(make_settings(tmp_path, unlock_link_rate_limit_per_minute=2)) as c:
        await login_as(c)
        await create(c, "tiny")
        assert (await guess(c.app, "tiny", "198.51.100.1")).status_code == 401
        assert (await guess(c.app, "tiny", "198.51.100.2")).status_code == 401
        assert (await guess(c.app, "tiny", "198.51.100.3")).status_code == 429
