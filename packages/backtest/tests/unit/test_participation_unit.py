"""Ordinary membership reconstruction retains explicit daily exclusions."""

import polars as pl
import pytest
from ditto_backtest.participation import apply_market_participation, daily_participation


def test_listing_end_after_first_hundred_open_intervals() -> None:
    roster: list[dict[str, object]] = [
        {
            "instrument_id": iid,
            "list_date": "2014-01-01",
            "effective_from": "2014-01-01",
            "effective_to": None,
            "delist_date": None,
        }
        for iid in range(101)
    ]
    roster[-1].update(delist_date="2026-07-14", effective_to="2026-07-14")
    rows = daily_participation(
        roster, ["2026-07-14"], warmup_days=0, knowledge_lag_days=0
    )
    assert rows.filter(pl.col("instrument_id") == 100)["status"].item() == "delisted"


@pytest.mark.pit
def test_late_listing_trading_day_warmup_and_half_open_membership() -> None:
    days = ["2026-01-30", "2026-02-02", "2026-02-03", "2026-02-09", "2026-02-10"]
    roster: list[dict[str, object]] = [
        {
            "instrument_id": 1,
            "effective_from": "2026-01-01",
            "effective_to": "2026-02-10",
            "list_date": "2020-01-01",
            "delist_date": None,
        },
        {
            "instrument_id": 2,
            "effective_from": "2026-01-01",
            "effective_to": None,
            "list_date": "2026-02-02",
            "delist_date": None,
        },
        {
            "instrument_id": 3,
            "effective_from": "2026-02-09",
            "effective_to": None,
            "list_date": "2020-01-01",
            "delist_date": None,
        },
    ]
    result = daily_participation(roster, days, warmup_days=2, knowledge_lag_days=0)
    late = result.filter(pl.col("instrument_id") == 2)
    assert late["warmup_available"].to_list() == [0, 0, 1, 2, 3]
    assert late["status"].to_list() == [
        "not_listed",
        "warmup",
        "warmup",
        "listing_rule_unavailable",
        "listing_rule_unavailable",
    ]
    assert late["requires_quote"].to_list() == [False, True, True, True, True]
    first = result.filter(pl.col("instrument_id") == 1)
    assert first["status"].to_list() == [
        "warmup",
        "warmup",
        "eligible",
        "eligible",
        "outside_universe",
    ]
    entrant = result.filter(pl.col("instrument_id") == 3)
    assert entrant["status"].to_list()[-3:] == [
        "outside_universe",
        "eligible",
        "eligible",
    ]


@pytest.mark.pit
def test_halts_and_zero_volume_do_not_create_signal_warmup_observations():
    days = [
        "2014-10-13",
        "2014-10-14",
        "2014-10-15",
        "2014-10-16",
        "2014-10-17",
        "2014-10-20",
        "2014-10-21",
    ]
    roster: list[dict[str, object]] = [
        {
            "instrument_id": 1,
            "effective_from": "2000-01-01",
            "effective_to": None,
            "list_date": "2000-01-01",
            "delist_date": None,
        }
    ]
    grid = daily_participation(roster, days, warmup_days=2, knowledge_lag_days=1)
    quotes = pl.DataFrame(
        {
            "instrument_id": [1] * 5,
            "trade_date": [
                "2014-10-13",
                "2014-10-16",
                "2014-10-17",
                "2014-10-20",
                "2014-10-21",
            ],
            "knowledge_date": [
                "2014-10-14",
                "2014-10-17",
                "2014-10-18",
                "2014-10-21",
                "2099-01-01",
            ],
        }
    )
    execution = pl.DataFrame(
        {
            "instrument_id": [1] * 7,
            "trade_date": days,
            "is_suspended": [False, True, True, False, False, False, False],
            "volume": [100.0, 0, 0, 100.0, 100.0, 0, 100.0],
        }
    )
    result = apply_market_participation(grid, execution, quotes, knowledge_lag_days=1)
    assert result["status"].to_list() == [
        "warmup",
        "suspended",
        "suspended",
        "warmup",
        "warmup",
        "zero_volume",
        "eligible",
    ]
    assert result["warmup_available"].to_list() == [0, 0, 1, 1, 1, 3, 3]
    assert result["factor_candidate"].to_list() == [False] * 5 + [True, True]
    known = execution.with_columns(
        pl.when(pl.col("trade_date") == days[5])
        .then(pl.lit(days[3]).str.to_date())
        .otherwise(None)
        .alias("halt_known_on")
    )
    assert apply_market_participation(
        grid,
        execution,
        quotes,
        knowledge_lag_days=1,
        announced_halts=known.select("instrument_id", "trade_date", "halt_known_on"),
    )["factor_candidate"].to_list() == [False] * 6 + [True]
    assert result["execution_available"].all()  # Held assets remain valuated.


@pytest.mark.pit
def test_pre_exchange_quotes_cannot_seed_bse_execution_or_warmup():
    days = ["2021-11-12", "2021-11-15", "2021-11-16"]
    roster: list[dict[str, object]] = [
        {
            "instrument_id": 1,
            "exchange": "BSE",
            "list_date": "2019-01-01",
            "effective_from": "2019-01-01",
            "effective_to": None,
            "delist_date": None,
        }
    ]
    grid = daily_participation(roster, days, warmup_days=1, knowledge_lag_days=0)
    history = pl.DataFrame(
        {"instrument_id": [1] * 3, "trade_date": days, "knowledge_date": days}
    )
    execution = history.with_columns(pl.lit(100.0).alias("volume"))
    result = apply_market_participation(grid, execution, history, knowledge_lag_days=0)
    assert result["requires_quote"].to_list() == [False, True, True]
    assert result["warmup_available"].to_list() == [0, 0, 1]
