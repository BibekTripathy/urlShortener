"""Link password minimum 8 (was 4): only NEW passwords are checked (create, PATCH, bulk).
Links whose stored password is 4-7 characters keep unlocking exactly as before."""

from conftest import link_id
from sqlalchemy import select, update

from app import auth
from app.cache import link_key
from app.models import Link

LINKS = "/api/v1/links"
BULK = "/api/v1/links/bulk"
URL = "https://example.com/"


async def create(c, alias: str, **extra):
    return await c.post(LINKS, json={"url": URL, "alias": alias, **extra})


async def stored_hash(app, code: str) -> str | None:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link.password_hash).where(Link.id == await link_id(app, code)))


async def test_create_needs_8_characters(auth_client):
    assert (await create(auth_client, "seven", password="1234567")).status_code == 422
    assert (await create(auth_client, "eight", password="12345678")).status_code == 201


async def test_spaces_count_and_are_kept(auth_client):
    r = await create(auth_client, "spaced", password="pass word")
    assert r.status_code == 201, r.text
    assert (await create(auth_client, "spaces8", password="        ")).status_code == 201
    ok = await auth_client.post("/spaced", data={"password": "pass word"})
    assert ok.status_code == 303 and ok.headers["location"] == URL
    for wrong in ("pass word ", "password", " pass word"):
        assert (await auth_client.post("/spaced", data={"password": wrong})).status_code == 401


async def test_patch_needs_8_characters(auth_client):
    await create(auth_client, "patched")
    r = await auth_client.patch(f"{LINKS}/patched", json={"password": "1234567"})
    assert r.status_code == 422
    assert (await auth_client.get(f"{LINKS}/patched")).json()["has_password"] is False
    assert await stored_hash(auth_client.app, "patched") is None
    r = await auth_client.patch(f"{LINKS}/patched", json={"password": "12345678"})
    assert r.status_code == 200 and r.json()["has_password"] is True


async def test_patch_with_a_short_password_keeps_the_old_one(auth_client):
    await create(auth_client, "keeps", password="oldpassword")
    before = await stored_hash(auth_client.app, "keeps")
    r = await auth_client.patch(f"{LINKS}/keeps", json={"password": "short12"})
    assert r.status_code == 422
    assert await stored_hash(auth_client.app, "keeps") == before


async def test_bulk_rejects_only_the_short_password_item(auth_client):
    items = [
        {"url": URL, "alias": "bulkok1"},
        {"url": URL, "alias": "bulkshort", "password": "1234567"},
        {"url": URL, "alias": "bulkeight", "password": "12345678"},
    ]
    r = await auth_client.post(BULK, json={"items": items})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["created"], body["failed"]) == (2, 1)
    res = body["results"]
    assert [x["ok"] for x in res] == [True, False, True]
    assert res[1]["error"]["status"] == 422
    assert (await auth_client.get(f"{LINKS}/bulkshort")).status_code == 404
    assert (await auth_client.get(f"{LINKS}/bulkeight")).json()["has_password"] is True


async def test_maximum_is_still_128(auth_client):
    assert (await create(auth_client, "max129", password="x" * 129)).status_code == 422
    assert (await create(auth_client, "max128", password="x" * 128)).status_code == 201


async def test_an_existing_4_character_password_still_unlocks(auth_client):
    app = auth_client.app
    await create(auth_client, "legacy")
    async with app.state.db.sessionmaker() as s:
        await s.execute(
            update(Link).where(Link.code == "legacy").values(
                password_hash=await auth.hash_password("abcd")
            )
        )
        await s.commit()
    await app.state.cache.delete(link_key("sho.rt", "legacy"))

    form = await auth_client.get("/legacy")
    assert form.status_code == 200 and "minlength" not in form.text.lower()
    assert (await auth_client.post("/legacy", data={"password": "abcd"})).status_code == 303
    assert (await auth_client.post("/legacy", data={"password": "abce"})).status_code == 401


async def test_an_empty_password_is_still_a_400(auth_client):
    await create(auth_client, "emptypw", password="12345678")
    r = await auth_client.post("/emptypw", data={"password": ""})
    assert r.status_code == 400 and "Enter the password." in r.text
