"""The released read of a canonical market: live display against the knowledge clock."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.canonical_market import CanonicalMarket
from ditto_application.published_history import (
    released_daily_facts,
    visible_daily_facts,
)
from ditto_data.provider import BarQuery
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


def _released_store(tmp_path: Path) -> CanonicalDataService:
    """
    One nightly release listing two rows it cannot vouch for: a session that had
    not closed when it was built, and a bar stamped knowable only in 2099.
    """
    store = CanonicalDataService(tmp_path / "canonical")
    rows = pl.concat([_price(date(2026, 12, 8), 10.0), _price(_SESSION, 11.0)])
    unknowable = _price(date(2026, 12, 7), 99_000.0).with_columns(
        knowledge_date=pl.lit(date(2099, 1, 1))
    )
    store.publish(
        {
            "stock_daily": CanonicalDataset(
                pl.concat([rows, _price(date(2026, 12, 10), 99.0), unknowable]),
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
    return store


@pytest.mark.pit
def test_released_read_shows_the_evening_session_the_knowledge_clock_hides() -> None:
    session = _price(_SESSION, 11.0)

    assert visible_daily_facts(session, _EVENING).is_empty()
    released = released_daily_facts(session, _RELEASED, cutoff=_EVENING)

    assert released["close"].to_list() == [11.0]
    # The session's own close is when the row became readable.
    assert released["availability_time"].to_list() == [_CLOSE]


@pytest.mark.pit
def test_released_read_waits_for_the_session_close() -> None:
    session = _price(_SESSION, 11.0)

    before = _CLOSE - timedelta(microseconds=1)
    assert released_daily_facts(session, before, cutoff=_EVENING).is_empty()
    assert released_daily_facts(session, _CLOSE, cutoff=_EVENING)[
        "close"
    ].to_list() == [11.0]


@pytest.mark.pit
def test_released_read_keeps_a_late_knowledge_stamp_hidden() -> None:
    """A stamp far past the next day says the bar is not knowable yet."""
    late = _price(_SESSION, 999_000.0).with_columns(
        knowledge_date=pl.lit(date(2099, 1, 1))
    )

    assert released_daily_facts(late, _RELEASED, cutoff=_EVENING).is_empty()
    known = datetime(2099, 1, 2, tzinfo=UTC)
    assert released_daily_facts(late, _RELEASED, cutoff=known)["close"].to_list() == [
        999_000.0
    ]


@pytest.mark.pit
def test_release_vouches_for_no_stamp_later_than_the_day_after() -> None:
    """The day after is the provider's routine stamp; a later one claims a delay."""
    night = datetime(2026, 12, 8, 14, 55, tzinfo=UTC)
    routine = _price(date(2026, 12, 7), 10.0)  # stamped 12-08
    delayed = routine.with_columns(
        knowledge_date=pl.lit(date(2026, 12, 9)), close=pl.lit(12.0)
    )

    released = released_daily_facts(
        pl.concat([routine, delayed]), night, cutoff=night + timedelta(minutes=10)
    )

    assert released["close"].to_list() == [10.0]
    # The knowledge clock lets it in at its own stamp: 12-09 00:00 Shanghai.
    known = datetime(2026, 12, 8, 16, tzinfo=UTC)
    assert released_daily_facts(delayed, night, cutoff=known)["close"].to_list() == [
        12.0
    ]


def test_released_read_requires_knowledge_and_receipt_identity() -> None:
    unstamped = _price(_SESSION, 11.0).with_columns(knowledge_date=pl.lit(None))

    with pytest.raises(ValueError, match="canonical factor input lacks knowledge_date"):
        released_daily_facts(unstamped, _RELEASED, cutoff=_EVENING)


def test_a_row_without_its_session_is_refused_on_either_clock() -> None:
    """Without its session a row has no close to wait for; do not read it."""
    undated = _price(_SESSION, 11.0).with_columns(
        trade_date=pl.lit(None, dtype=pl.Date)
    )

    with pytest.raises(ValueError, match="canonical factor input lacks trade_date"):
        visible_daily_facts(undated, _EVENING)
    with pytest.raises(ValueError, match="canonical factor input lacks trade_date"):
        released_daily_facts(undated, _RELEASED, cutoff=_EVENING)


@pytest.mark.pit
def test_market_released_read_stops_at_the_release_time(tmp_path: Path) -> None:
    store = _released_store(tmp_path)
    query = CanonicalRead(instrument_ids=(1000001,))

    # The decision read still waits for the knowledge date of the last session.
    assert CanonicalMarket.bind(store, _EVENING).prices(query)["close"].to_list() == [
        10.0
    ]
    released = CanonicalMarket.bind(store, _EVENING, released=True)

    assert released.prices(query)["close"].to_list() == [10.0, 11.0]


def test_selection_refuses_a_released_market(tmp_path: Path) -> None:
    """Stock selection decides; it must not read the display clock."""
    market = CanonicalMarket.bind(_released_store(tmp_path), _EVENING, released=True)

    with pytest.raises(ValueError, match="selection cannot read released sessions"):
        market.get_bars(
            BarQuery(instruments=("600519.SH",), start="2026-12-08", end="2026-12-09")
        )
