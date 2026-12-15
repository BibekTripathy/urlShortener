"""M6: bulk creation (per-item savepoints, per-item rate limit) and the CSV export."""

import csv
import io
from datetime import UTC, datetime

from conftest import auth_headers, login_as, make_client, make_settings, register
from sqlalchemy import select
from test_domains import FakeResolver, add_domain, verified_domain

from app.models import Link
from app.routes_links import csv_safe

LINKS = "/api/v1/links"
BULK = "/api/v1/links/bulk"
EXPORT = "/api/v1/links/export.csv"


async def bulk(client, items, headers=None, status=200) -> dict:
    r = await client.post(BULK, json={"items": items}, headers=headers)
    assert r.status_code == status, r.text
    return r.json()


async def codes_in_db(app) -> dict[str, str]:
    async with app.state.db.sessionmaker() as s:
        return {link.code: link.url for link in await s.scalars(select(Link))}


def errors(body: dict) -> dict[int, tuple[int, str]]:
    return {
        r["index"]: (r["error"]["status"], r["error"]["detail"])
        for r in body["results"] if not r["ok"]
    }


# --- bulk create ---------------------------------------------------------------------------

async def test_mixed_batch_reports_per_item_and_persists_valid(auth_client):
    r = await auth_client.post(LINKS, json={"url": "https://taken.example", "alias": "taken"})
    assert r.status_code == 201
    body = await bulk(auth_client, [
        {"url": "https://a.example/1"},                          # 0 ok, random code
        {"url": "not a url"},                                    # 1 bad url -> 422
        {"url": "https://b.example", "alias": "dup"},            # 2 ok
        {"url": "https://c.example", "alias": "dup"},            # 3 duplicate in batch -> 409
        {"url": "https://d.example", "alias": "taken"},          # 4 already taken -> 409
        {"url": "https://e.example", "alias": "a!"},             # 5 bad alias -> 422
        {"url": "https://f.example", "expires_in_days": 0},      # 6 bad days -> 422
        {"url": "http://sho.rt/loop"},                           # 7 loop -> 422
        {"url": "https://g.example", "alias": "ok-2", "expires_in_days": 7},  # 8 ok
        {"alias": "nourl"},                                      # 9 missing url -> 422
    ])
    assert [r["index"] for r in body["results"]] == list(range(10))
    assert (body["created"], body["failed"]) == (3, 7)
    errs = errors(body)
    assert {i: s for i, (s, _) in errs.items()} == {
        1: 422, 3: 409, 4: 409, 5: 422, 6: 422, 7: 422, 9: 422,
    }
    assert errs[3][1] == "alias already taken"
    assert "alias" in errs[5][1] and "expires_in_days" in errs[6][1] and "url" in errs[9][1]
    assert errs[7][1] == "cannot shorten links to this service"
    ok = {r["index"]: r["link"] for r in body["results"] if r["ok"]}
    assert ok[2]["code"] == "dup" and ok[2]["short_url"] == "http://sho.rt/dup"
    assert ok[8]["expires_at"] is not None and ok[0]["url"] == "https://a.example/1"
    assert all(r["error"] is None for r in body["results"] if r["ok"])

    db = await codes_in_db(auth_client.app)
    assert db["dup"] == "https://b.example" and db["ok-2"] == "https://g.example"
    assert db[ok[0]["code"]] == "https://a.example/1"
    assert db["taken"] == "https://taken.example"
    assert len(db) == 4
    # created links redirect and are listed
    assert (await auth_client.get("/dup")).headers["location"] == "https://b.example"
    assert (await auth_client.get(LINKS)).json()["total"] == 4


async def test_deleted_alias_stays_reserved_in_bulk(auth_client):
    await auth_client.post(LINKS, json={"url": "https://x.example", "alias": "gone"})
    assert (await auth_client.delete(f"{LINKS}/gone")).status_code == 204
    body = await bulk(auth_client, [{"url": "https://y.example", "alias": "gone"}])
    assert errors(body) == {0: (409, "alias already taken")}


async def test_bulk_size_limits(auth_client):
    await bulk(auth_client, [], status=422)
    await bulk(auth_client, [{"url": f"https://e.example/{i}"} for i in range(101)], status=422)
    body = await bulk(auth_client, [{"url": f"https://e.example/{i}"} for i in range(100)])
    assert body["created"] == 100
    await bulk(auth_client, ["https://not-an-object.example"], status=422)
    r = await auth_client.post(BULK, json={})
    assert r.status_code == 422


async def test_bulk_requires_login_and_csrf(client):
    item = [{"url": "https://e.example"}]
    assert (await client.post(BULK, json={"items": item})).status_code == 401
    token = await register(client)
    r = await client.post(BULK, json={"items": item}, headers=auth_headers(token, csrf=False))
    assert r.status_code == 403
    assert await codes_in_db(client.app) == {}
    r = await client.post(BULK, json={"items": item}, headers=auth_headers(token))
    assert r.status_code == 200 and r.json()["created"] == 1


async def test_bulk_rate_limit_counts_each_item(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=3)) as c:
        await login_as(c)
        body = await bulk(c, [
            {"url": "https://e.example/0"},
            {"url": ""},  # schema-invalid items don't use the budget
            {"url": "https://e.example/1"},
            {"url": "https://e.example/2"},
            {"url": "https://e.example/3"},
            {"url": "https://e.example/x", "alias": "a!"},
            {"url": "https://e.example/4"},
        ])
        assert [r["ok"] for r in body["results"]] == [True, False, True, True, False, False, False]
        assert {i: s for i, (s, _) in errors(body).items()} == {1: 422, 4: 429, 5: 422, 6: 429}
        assert errors(body)[4][1] == "rate limit exceeded"
        assert (body["created"], body["failed"]) == (3, 4)
        assert len(await codes_in_db(c.app)) == 3
        # the same per-user budget as single creates
        assert (await c.post(LINKS, json={"url": "https://e.example/5"})).status_code == 429
        body = await bulk(c, [{"url": "https://e.example/6"}])
        assert errors(body) == {0: (429, "rate limit exceeded")}


async def test_bulk_per_item_domain_checks(auth_client):
    dns = FakeResolver()
    auth_client.app.state.resolver = dns
    mine = await verified_domain(auth_client, dns)
    pending = await add_domain(auth_client, "pending.example.com")
    other_headers = auth_headers(await register(auth_client, "other@example.com"))
    theirs = await verified_domain(auth_client, dns, "theirs.example.com", headers=other_headers)
    primary = auth_client.app.state.primary_domain_id

    body = await bulk(auth_client, [
        {"url": "https://e.example/0", "alias": "same", "domain_id": mine["id"]},
        {"url": "https://e.example/1", "alias": "same", "domain_id": pending["id"]},
        {"url": "https://e.example/2", "alias": "same", "domain_id": theirs["id"]},
        {"url": "https://e.example/3", "alias": "same", "domain_id": 9999},
        {"url": "https://e.example/4", "alias": "same"},  # primary: a different domain
        {"url": "https://e.example/5", "alias": "same", "domain_id": primary},  # dup on primary
        {"url": "https://go.example.com/x"},  # loop to my verified domain
    ])
    assert errors(body) == {
        1: (422, "domain is not verified yet"),
        2: (404, "domain not found"),
        3: (404, "domain not found"),
        5: (409, "alias already taken"),
        6: (422, "cannot shorten links to this service"),
    }
    links = {r["index"]: r["link"] for r in body["results"] if r["ok"]}
    assert links[0]["short_url"] == "http://go.example.com/same"
    assert links[4]["short_url"] == "http://sho.rt/same"


async def test_bulk_and_export_routes_not_shadowed(auth_client):
    # an alias spelled like the literal path still works through /links/{code}
    await bulk(auth_client, [{"url": "https://e.example/b", "alias": "bulk"}])
    r = await auth_client.get(f"{LINKS}/bulk")
    assert r.status_code == 200 and r.json()["url"] == "https://e.example/b"
    r = await auth_client.get(EXPORT)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert (await auth_client.post(BULK, json={"items": [{"url": "https://e.example"}]})
            ).status_code == 200


# --- CSV export ----------------------------------------------------------------------------

def test_csv_safe_guards_formula_cells():
    for bad in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx"):
        assert csv_safe(bad) == f"'{bad}"
    assert csv_safe("https://e.example/=x") == "https://e.example/=x"
    assert csv_safe(None) == "" and csv_safe(5) == "5"
    assert csv_safe(datetime(2026, 1, 2, tzinfo=UTC)) == "2026-01-02T00:00:00+00:00"


async def test_export_csv(auth_client):
    tricky = 'https://e.example/?q="a,b"&x=1'
    await bulk(auth_client, [
        {"url": tricky, "alias": "-cmd"},
        {"url": "https://e.example/2", "alias": "plain", "expires_in_days": 3},
        {"url": "https://e.example/3", "alias": "gone"},
    ])
    assert (await auth_client.delete(f"{LINKS}/gone")).status_code == 204
    other = auth_headers(await register(auth_client, "other@example.com"))
    r = await auth_client.post(LINKS, json={"url": "https://e.example/o", "alias": "theirs"},
                               headers=other)
    assert r.status_code == 201
    await auth_client.get("/plain")  # a pending (buffered) click is included

    r = await auth_client.get(EXPORT)
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="links.csv"'
    assert r.headers["cache-control"] == "no-store"
    assert '"https://e.example/?q=""a,b""&x=1"' in r.text  # quoted by the csv module
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == [
        "short_url", "code", "domain", "url", "clicks", "created_at", "expires_at",
    ]
    data = {row[1]: row for row in rows[1:]}
    assert set(data) == {"'-cmd", "plain"}  # not deleted, not someone else's
    assert data["'-cmd"][0] == "http://sho.rt/-cmd" and data["'-cmd"][3] == tricky
    assert data["'-cmd"][2] == "sho.rt" and data["'-cmd"][6] == ""
    assert data["plain"][4] == "1" and data["plain"][6] != ""
    assert datetime.fromisoformat(data["plain"][5]).tzinfo is not None


async def test_export_csv_requires_login(client):
    assert (await client.get(EXPORT)).status_code == 401


async def test_export_csv_many_links(auth_client):
    for start in range(0, 500, 100):
        await bulk(auth_client, [{"url": f"https://e.example/{i}"} for i in range(start, start + 100)])
    rows = list(csv.reader(io.StringIO((await auth_client.get(EXPORT)).text)))
    assert len(rows) == 501
    assert len({row[1] for row in rows[1:]}) == 500
