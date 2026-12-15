"""Helpers shared after the dedup cleanup: charge_all, sha256_hex."""

import pytest
from fastapi import HTTPException

from app.ratelimit import charge_all


class _Limiter:
    window = 60.0

    def __init__(self, refuse: set[str]):
        self.refuse = refuse
        self.seen: list[str] = []

    async def allow(self, key: str) -> bool:
        self.seen.append(key)
        return key not in self.refuse


async def test_charge_all_charges_every_bucket_even_after_a_refusal():
    lim = _Limiter({"a"})
    with pytest.raises(HTTPException) as e:
        await charge_all(lim, "a", "b", "c")
    assert lim.seen == ["a", "b", "c"]
    assert e.value.status_code == 429
    assert e.value.detail == "too many attempts, try again later"
    assert e.value.headers == {"Retry-After": "60"}


async def test_charge_all_passes_when_all_have_room():
    lim = _Limiter(set())
    await charge_all(lim, "a", "b")
    assert lim.seen == ["a", "b"]
