"""M3 QR codes: SVG/PNG rendering, owner-only access, `src=qr` click source."""

import xml.etree.ElementTree as ET

import pytest
from conftest import login_as, make_client

from app.clicks import flush
from app.qr import render_qr

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


async def _new_link(client) -> str:
    r = await client.post("/api/v1/links", json={"url": "https://example.com/qr"})
    assert r.status_code == 201, r.text
    return r.json()["code"]


async def test_qr_svg(auth_client):
    code = await _new_link(auth_client)
    r = await auth_client.get(f"/api/v1/links/{code}/qr")  # svg is the default
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert r.text.lstrip().startswith(("<svg", "<?xml"))
    root = ET.fromstring(r.content)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    # The encoded target is the short URL tagged with src=qr.
    assert f"http://sho.rt/{code}?src=qr" in r.text


async def test_qr_png(auth_client):
    code = await _new_link(auth_client)
    r = await auth_client.get(f"/api/v1/links/{code}/qr?format=png&size=512")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"].startswith("private")
    assert r.content.startswith(PNG_MAGIC)
    width = int.from_bytes(r.content[16:20], "big")  # IHDR width
    assert 256 < width <= 512


def test_render_qr_size_scales():
    small = render_qr("http://sho.rt/abc?src=qr", "png", 64)
    big = render_qr("http://sho.rt/abc?src=qr", "png", 1024)
    w = lambda b: int.from_bytes(b[16:20], "big")
    assert w(small) < w(big) <= 1024


async def test_qr_unknown_code(auth_client):
    assert (await auth_client.get("/api/v1/links/nope404/qr")).status_code == 404


@pytest.mark.parametrize("query", ["format=gif", "format=", "format=SVG"])
async def test_qr_bad_format(auth_client, query):
    code = await _new_link(auth_client)
    assert (await auth_client.get(f"/api/v1/links/{code}/qr?{query}")).status_code == 422


@pytest.mark.parametrize("size", ["0", "63", "2049", "100000", "abc", "-5"])
async def test_qr_bad_size(auth_client, size):
    code = await _new_link(auth_client)
    assert (await auth_client.get(f"/api/v1/links/{code}/qr?size={size}")).status_code == 422


async def test_qr_owner_only(settings):
    async with make_client(settings) as c:
        await login_as(c, "owner@example.com")
        owner = dict(c.headers)
        code = await _new_link(c)
        c.headers.clear()
        assert (await c.get(f"/api/v1/links/{code}/qr")).status_code == 401
        await login_as(c, "intruder@example.com")
        r = await c.get(f"/api/v1/links/{code}/qr")
        assert r.status_code == 404 and r.json()["detail"] == "link not found"
        assert (await c.get(f"/api/v1/links/{code}/qr", headers=owner)).status_code == 200


async def test_qr_scan_recorded_as_source(auth_client):
    code = await _new_link(auth_client)
    r = await auth_client.get(f"/{code}?src=qr")
    assert r.status_code == 302
    await flush(auth_client.app.state.clicks, auth_client.app.state.db.sessionmaker)
    stats = (await auth_client.get(f"/api/v1/links/{code}/stats")).json()
    assert stats["sources"] == [{"name": "qr", "count": 1}]
