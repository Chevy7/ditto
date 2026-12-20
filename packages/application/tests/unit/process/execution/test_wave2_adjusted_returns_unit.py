"""Wave 2 proxy returns and drawdown marks use adjusted closes (local-201 S1B)."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
    _load_daily_closes_by_date,
)
from ditto_data.lake.query_service import LakeQueryService

# A 10-for-10 split: the raw close halves on the ex-date while the factor doubles.
_CLOSES = [10.0, 10.0, 5.0, 5.1]
_FACTORS = [1.0, 1.0, 2.0, 2.0]
_DATES = [date(2026, 12, 1) + timedelta(days=day) for day in range(4)]


def _bars(
    closes: list[float] | None = None,
    factors: list[float | None] | None = None,
    *,
    factor_col: str = "adj_factor",
) -> pl.DataFrame:
    prices = closes or _CLOSES
    return pl.DataFrame(
        {
            "instrument_id": [1] * len(prices),
            "trade_date": _DATES[: len(prices)],
            "open": prices,
            "high": prices,
            "low": prices,
            "close": prices,
            factor_col: factors or _FACTORS,
        }
    )


class _FakeLake:
    def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
        self._frames = frames

    def query(self, dataset: str, **kwargs: Any) -> pl.DataFrame:
        return self._frames.get(dataset, pl.DataFrame())


def _proxy_returns(frame: pl.DataFrame, *, dataset: str = "eq_bars_daily"):
    owner = cast(
        Wave2EodSignalAutomation,
        SimpleNamespace(_lake_query=_FakeLake({dataset: frame})),
    )
    # Only ``self._lake_query`` is read, so a stub owner is enough.
    pivoted = Wave2EodSignalAutomation._load_pivoted_daily_returns(
        owner, all_iids=[1], as_of_date=_DATES[-1], lookback_days=10
    )
    return None if pivoted is None else pivoted["1"].to_list()


def _drawdown_prices(frame: pl.DataFrame) -> dict[str, dict[int, float]]:
    return _load_daily_closes_by_date(
        cast(LakeQueryService, _FakeLake({"eq_bars_daily": frame})),
        instrument_ids=[1],
        start_date=_DATES[0],
        end_date=_DATES[-1],
    )


def test_proxy_returns_do_not_read_a_split_as_a_crash() -> None:
    returns = _proxy_returns(_bars())

    assert len(returns) == 3
    # The raw close halves on the ex-date: -50%. Adjusted it is flat.
    assert returns[1] == pytest.approx(0.0, abs=1e-6)
    assert returns[2] == pytest.approx(0.02, abs=1e-6)


def test_proxy_returns_adjust_etf_bars_with_fund_adj() -> None:
    returns = _proxy_returns(
        _bars(factor_col="adj_factor"), dataset="etf_bars_nav_daily"
    )

    assert returns[1] == pytest.approx(0.0, abs=1e-6)


def test_adjusted_prices_refuse_to_fall_back_to_raw_closes() -> None:
    frame = _bars().drop("adj_factor")

    assert _proxy_returns(frame) is None
    assert _drawdown_prices(frame) == {}


@pytest.mark.parametrize(
    "factors",
    [[1.0, 0.0, 2.0, 2.0], [1.0, None, 2.0, 2.0]],
    ids=["non-positive", "null"],
)
def test_a_bar_without_a_usable_factor_is_skipped_not_priced_raw(
    factors: list[float | None],
) -> None:
    # One suspended-valuation bar has no factor. It is dropped and the other
    # days stay adjusted, instead of blanking the whole scan or reading -50%.
    frame = _bars(factors=factors)

    assert _proxy_returns(frame) == pytest.approx([0.0, 0.02])
    assert sorted(_drawdown_prices(frame)) == [
        day.isoformat() for day in (_DATES[0], _DATES[2], _DATES[3])
    ]


def test_drawdown_scan_marks_positions_on_the_latest_price_scale() -> None:
    prices = _drawdown_prices(_bars())

    assert [prices[day.isoformat()][1] for day in _DATES] == pytest.approx(
        [5.0, 5.0, 5.0, 5.1]
    )
