"""The released read of a canonical market: live display against the knowledge clock."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.canonical_market import CanonicalMarket
from ditto_application.published_history import (
    published_daily_facts,
    visible_daily_facts,
)
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)

_SESSION = date(2026, 12, 9)
_CLOSE = datetime(2026, 12, 9, 7, tzinfo=UTC)  # 15:00 Asia/Shanghai
_RELEASED = datetime(2026, 12, 9, 14, 55, tzinfo=UTC)  # the nightly release
_EVENING = _RELEASED + timedelta(minutes=10)


def _price(day: date, close: float) -> pl.DataFrame:
    """One stock row stamped with the provider's T+1 knowledge date."""
    return pl.DataFrame(
        {
            "trade_date": [day],
            "knowledge_date": [day + timedelta(days=1)],
            "source_snapshot_id": ["bars"],
            "instrument_id": [1000001],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "pre_close": [close],
            "volume": [1.0],
            "amount": [1.0],
        }
    )


@pytest.mark.pit
def test_released_read_shows_the_evening_session_the_knowledge_clock_hides() -> None:
    session = _price(_SESSION, 11.0)

    assert visible_daily_facts(session, _EVENING).is_empty()
    released = published_daily_facts(session, _EVENING)

    assert released["close"].to_list() == [11.0]
    # The session's own close is when the row became readable.
    assert released["availability_time"].to_list() == [_CLOSE]


@pytest.mark.pit
def test_released_read_waits_for_the_session_close() -> None:
    session = _price(_SESSION, 11.0)

    assert published_daily_facts(session, _CLOSE - timedelta(microseconds=1)).is_empty()
    assert published_daily_facts(session, _CLOSE)["close"].to_list() == [11.0]


def test_released_read_requires_knowledge_and_receipt_identity() -> None:
    unstamped = _price(_SESSION, 11.0).with_columns(knowledge_date=pl.lit(None))

    with pytest.raises(ValueError, match="canonical factor input lacks knowledge_date"):
        published_daily_facts(unstamped, _EVENING)


def test_market_released_read_stops_at_the_release_time(tmp_path: Path) -> None:
    """A session the release was built before it closed is not in it, even if listed."""
    store = CanonicalDataService(tmp_path / "canonical")
    rows = pl.concat([_price(date(2026, 12, 8), 10.0), _price(_SESSION, 11.0)])
    store.publish(
        {
            "stock_daily": CanonicalDataset(
                pl.concat([rows, _price(date(2026, 12, 10), 99.0)]),
                "trade_date",
                ("instrument_id", "trade_date"),
            )
        },
        PublicationInputs(
            source_observations=("bars",),
            source_cutoff=_RELEASED,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
            scope_key="csi_a_share",
        ),
    )
    query = CanonicalRead(instrument_ids=(1000001,))

    # The decision read still waits for the knowledge date of the last session.
    assert CanonicalMarket.bind(store, _EVENING).prices(query)["close"].to_list() == [
        10.0
    ]
    released = CanonicalMarket.bind(store, _EVENING, published=True)

    assert released.prices(query)["close"].to_list() == [10.0, 11.0]
