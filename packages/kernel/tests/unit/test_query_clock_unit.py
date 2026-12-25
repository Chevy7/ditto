"""Unit and PIT tests for QueryClock in ditto_kernel."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, cast

import pytest
from ditto_kernel.query_clock import POST_CLOSE, PRE_OPEN, QueryClock


@pytest.mark.unit
@pytest.mark.pit
def test_query_clock_total_ordering_and_equality() -> None:
    d1 = date(2026, 6, 1)
    d2 = date(2026, 6, 2)

    c1_pre = QueryClock.pre_open(d1)
    c1_post = QueryClock.post_close(d1)
    c2_pre = QueryClock.pre_open(d2)
    c2_post = QueryClock.post_close(d2)

    assert c1_pre < c1_post < c2_pre < c2_post
    assert c1_pre <= QueryClock(d1, PRE_OPEN)
    assert c1_post >= QueryClock(d1, POST_CLOSE)
    assert c1_pre == QueryClock(d1, "PRE_OPEN")
    assert hash(c1_pre) == hash(QueryClock(d1, "PRE_OPEN"))
    assert c1_pre.to_cache_key() == "2026-06-01:PRE_OPEN"
    assert c1_post.to_cache_key() == "2026-06-01:POST_CLOSE"
    assert c1_pre.beijing_cutoff_label() == "09:00 CST"
    assert c1_post.beijing_cutoff_label() == "20:30 CST"


@pytest.mark.unit
@pytest.mark.pit
def test_query_clock_fails_closed_on_missing_or_invalid_inputs() -> None:
    with pytest.raises(TypeError):
        # datetime is a subclass of date and must be rejected to prevent ambiguity
        QueryClock(datetime(2026, 6, 1, 9, 0), PRE_OPEN)

    with pytest.raises(ValueError, match="phase"):
        QueryClock(date(2026, 6, 1), cast(Any, "pre_open"))

    with pytest.raises(ValueError, match="as_of_date"):
        QueryClock.parse(None, PRE_OPEN)

    with pytest.raises(ValueError, match="phase"):
        QueryClock.parse("2026-06-01", None)

    with pytest.raises(ValueError, match="as_of_date"):
        QueryClock.parse("2026/06/01", PRE_OPEN)

    parsed = QueryClock.parse("2026-06-01", "POST_CLOSE")
    assert parsed == QueryClock.post_close(date(2026, 6, 1))
    assert QueryClock.parse(date(2026, 6, 1), "PRE_OPEN") == QueryClock.pre_open(
        date(2026, 6, 1)
    )

    with pytest.raises(TypeError, match="date"):
        QueryClock(as_of_date=cast(Any, "2026-06-01"), phase=PRE_OPEN)

    with pytest.raises(TypeError, match="datetime"):
        QueryClock.parse(datetime(2026, 6, 1, 9, 0), PRE_OPEN)

    with pytest.raises(ValueError, match="as_of_date"):
        QueryClock.parse("2026-6-1", PRE_OPEN)

    assert QueryClock.__lt__(parsed, "other") is NotImplemented
    assert QueryClock.__le__(parsed, "other") is NotImplemented
    assert QueryClock.__gt__(parsed, "other") is NotImplemented
    assert QueryClock.__ge__(parsed, "other") is NotImplemented
    assert parsed > QueryClock.pre_open(date(2026, 6, 1))


def test_pit_policy_constants_are_stable_manifest_values() -> None:
    """PIT manifest fields should use stable cross-package string values."""
    from ditto_kernel.query_clock import (
        DEFAULT_PIT_TIME_COLUMN,
        PIT_POLICY_FAIL_CLOSED,
    )

    assert DEFAULT_PIT_TIME_COLUMN == "knowledge_date"
    assert PIT_POLICY_FAIL_CLOSED == "knowledge_date_fail_closed"
