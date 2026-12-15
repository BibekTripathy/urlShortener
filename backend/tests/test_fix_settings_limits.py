"""The limits added by the bug fixes must be positive: 0 / negative values would silently
break the click-event cap (LTRIM), the unlock bucket or the short cache TTL."""

import pytest
from conftest import make_settings
from pydantic import ValidationError

FIELDS = [
    "click_events_max", "memory_cache_ttl_multi_seconds",
    "unlock_link_rate_limit_per_minute", "workers",
]


@pytest.mark.parametrize("name", FIELDS)
@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_values_are_rejected(tmp_path, name, value):
    with pytest.raises(ValidationError, match=name):
        make_settings(tmp_path, **{name: value})


@pytest.mark.parametrize("name", FIELDS)
def test_one_is_accepted(tmp_path, name):
    assert getattr(make_settings(tmp_path, **{name: 1}), name) == 1


def test_defaults_still_load(tmp_path):
    s = make_settings(tmp_path)
    assert (s.click_events_max, s.memory_cache_ttl_multi_seconds) == (100_000, 5)
    assert (s.unlock_link_rate_limit_per_minute, s.workers) == (30, 1)
