"""Lake v2 + QueryClock forward-return label service unit tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.forward_return_service import (
    ForwardReturnOptions,
    ForwardReturnService,
)
from ditto_kernel.query_clock import QueryClock
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)

_DAYS = [date(2026, 1, d) for d in (2, 5, 6, 7, 8, 9, 12)]


def _seed_market(
    tmp_path: Path,
    *,
    asset_class: Literal["stock", "etf"] = "stock",
    missing_session: bool = False,
    split_on_day2: bool = False,
    suspended_id2_on_day2: bool = False,
    delist_id2_on_day2: bool = False,
):
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.store, date(2026, 1, 1), date(2026, 1, 15))
    seed_instruments(
        fx.store,
        [1, 2],
        asset_class=asset_class,
        delist_dates={2: _DAYS[2]} if delist_id2_on_day2 else None,
    )
    closes_1 = [10.0, 20.0, 22.0, 44.0, 110.0, 121.0, 242.0]
    closes_2 = [10.0, 20.0, 22.0, 44.0, 110.0, 121.0, 242.0]
    adj_col = "fund_adj" if asset_class == "etf" else "adj_factor"
    adj_vals = [1.0, 1.0, 2.0, 2.0, 2.0, 2.0, 2.0] if split_on_day2 else [1.0] * 7
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * 7 + [2] * 7,
            "trade_date": _DAYS * 2,
            "close": closes_1 + closes_2,
            adj_col: adj_vals * 2,
        }
    )
    if missing_session:
        bars = bars.filter(pl.col("trade_date") != _DAYS[2])
    if suspended_id2_on_day2 and asset_class == "stock":
        bars = bars.with_columns(
            ((pl.col("instrument_id") == 2) & (pl.col("trade_date") == _DAYS[2])).alias(
                "is_suspended"
            )
        )
    if asset_class == "etf":
        write_etf_bars(fx.writer, bars)
    else:
        write_equity_bars(fx.writer, bars)
    return fx


def _factor_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1, 2, 1, 2],
            "trade_date": [_DAYS[0], _DAYS[0], _DAYS[1], _DAYS[1]],
            "value": [1.0, 2.0, 1.5, 2.5],
        }
    )


@pytest.mark.pit
def test_forward_returns_compute_exact_next_session_returns_and_respect_clock(
    tmp_path: Path,
) -> None:
    fx = _seed_market(tmp_path)
    # Full window up to 2026-01-12 sees all returns
    full_svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(clock=QueryClock.post_close(_DAYS[-1])),
    )
    labels = full_svc.compute("stock", "2026-01-05", "2026-01-05", 1)
    assert labels["forward_return"].to_list() == pytest.approx([0.1, 0.1])

    # Clock truncated at 2026-01-05 POST_CLOSE: exit session 2026-01-06 is
    # future -> immature!
    truncated_svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(clock=QueryClock.post_close(_DAYS[1])),
    )
    sessions = truncated_svc.label_sessions(1)
    assert _DAYS[1] not in sessions["trade_date"].to_list()


@pytest.mark.pit
@pytest.mark.parametrize("asset_class", ["stock", "etf"])
@pytest.mark.parametrize("adj", ["hfq", "qfq"])
def test_adjusted_labels_apply_endpoint_adjustment_factors(
    tmp_path: Path,
    asset_class: Literal["stock", "etf"],
    adj: str,
) -> None:
    fx = _seed_market(tmp_path, asset_class=asset_class, split_on_day2=True)
    svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(
            asset_class=asset_class,
            clock=QueryClock.post_close(_DAYS[-1]),
        ),
    )
    labels = svc.compute(asset_class, "2026-01-05", "2026-01-05", 1, adj)
    # close 20.0 -> 22.0 with adj_factor 1.0 -> 2.0 => (22*2)/(20*1) - 1 = 1.2
    assert labels["forward_return"].to_list() == pytest.approx([1.2, 1.2])


@pytest.mark.pit
def test_missing_exit_session_price_excludes_unpriced_label_instead_of_skipping_ahead(
    tmp_path: Path,
) -> None:
    fx = _seed_market(tmp_path, missing_session=True)
    svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(
            clock=QueryClock.post_close(_DAYS[-1]),
            saved_diagnostics=True,
        ),
    )
    labels = svc.compute("stock", "2026-01-05", "2026-01-05", 1)
    assert labels.is_empty()
    sample, _, exclusions = svc.sample("2026-01-05", "2026-01-05", 1)
    assert sample.labeled_count == 0
    assert sample.unpriced_label_count == 2
    assert exclusions is not None
    assert len(exclusions) > 0


@pytest.mark.pit
def test_suspended_exit_session_excluded_with_diagnostic_reason(tmp_path: Path) -> None:
    fx = _seed_market(tmp_path, suspended_id2_on_day2=True)
    svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(
            clock=QueryClock.post_close(_DAYS[-1]),
            saved_diagnostics=True,
        ),
    )
    labels = svc.compute("stock", "2026-01-05", "2026-01-05", 1)
    assert labels["instrument_id"].to_list() == [1]
    assert labels["forward_return"].to_list() == pytest.approx([0.1])


@pytest.mark.pit
def test_align_factor_filters_closed_days_and_nonfinite_values(tmp_path: Path) -> None:
    fx = _seed_market(tmp_path)
    mixed = pl.DataFrame(
        {
            "instrument_id": [1, 2, 1],
            "trade_date": [date(2026, 1, 3), _DAYS[1], _DAYS[1]],  # Jan 3 is Saturday
            "value": [1.0, float("nan"), 3.0],
        }
    )
    svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=mixed,
        options=ForwardReturnOptions(clock=QueryClock.post_close(_DAYS[-1])),
    )
    aligned = svc.align_factor(mixed)
    assert aligned.height == 1
    assert aligned["instrument_id"].to_list() == [1]
    assert aligned["trade_date"].to_list() == [_DAYS[1]]


def test_fails_closed_when_clock_cannot_be_resolved_from_empty_lake(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    empty = pl.DataFrame(
        schema={"instrument_id": pl.Int64, "trade_date": pl.Date, "value": pl.Float64}
    )
    with pytest.raises(AppQueryError, match="QueryClock"):
        ForwardReturnService(lake_market=fx.lake_market, factor_frame=empty)


@pytest.mark.pit
def test_pre_open_treats_same_day_exit_as_immature_and_delist_is_half_open(
    tmp_path: Path,
) -> None:
    fx = _seed_market(tmp_path, delist_id2_on_day2=True)
    # _DAYS = [Jan 2, Jan 5, Jan 6, Jan 7, ...]
    # For holding_period=1, decision Jan 5 has exit_date == Jan 6 (_DAYS[2]).
    # At PRE_OPEN(Jan 6), Jan 6 close is NOT known yet -> immature!
    pre_open_svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(
            clock=QueryClock.pre_open(_DAYS[2]),
            saved_diagnostics=True,
        ),
    )
    pre_sessions = pre_open_svc.label_sessions(1)
    assert _DAYS[1] not in pre_sessions["trade_date"].to_list()
    assert _DAYS[0] in pre_sessions["trade_date"].to_list()
    pre_sample, _, _ = pre_open_svc.sample("2026-01-05", "2026-01-05", 1)
    assert pre_sample.immature_label_count == 2
    assert pre_sample.labeled_count == 0

    # At POST_CLOSE(Jan 6), Jan 6 close IS known -> mature!
    post_close_svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(
            clock=QueryClock.post_close(_DAYS[2]),
            saved_diagnostics=True,
        ),
    )
    post_sessions = post_close_svc.label_sessions(1)
    assert _DAYS[1] in post_sessions["trade_date"].to_list()

    # Half-open delist boundary: inst 2 has delist_date == _DAYS[2] (Jan 6),
    # so eligible_count is 2 on Jan 5 (_DAYS[1]) and 1 on Jan 6 (_DAYS[2])!
    full_svc = ForwardReturnService(
        lake_market=fx.lake_market,
        factor_frame=_factor_frame(),
        options=ForwardReturnOptions(clock=QueryClock.post_close(_DAYS[-1])),
    )
    eligible = full_svc._eligible_counts(_DAYS[1], _DAYS[2])
    assert eligible is not None
    by_day = dict(
        zip(
            eligible["trade_date"].to_list(),
            eligible["eligible_count"].to_list(),
            strict=True,
        )
    )
    assert by_day[_DAYS[1]] == 2
    assert by_day[_DAYS[2]] == 1
