"""Wave 2 execution bars must carry exchange price limits (local-201 S1A)."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.processes.backtest_lake.lake_rules_and_actions import (
    _asset_bar_expressions,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.paper_auto_follow import (
    PaperAutoFollowExecutor,
)
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.panel.etf_price_limits import etf_limit_expr
from ditto_kernel.microstructure import etf_price_limits
from ditto_kernel.query_clock import QueryClock

from ._paper_process_fixtures import seed_paper_account_and_session


class _FakeLake:
    def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
        self._frames = frames

    def query(self, dataset: str, **kwargs: Any) -> pl.DataFrame:
        _ = kwargs
        return self._frames.get(dataset, pl.DataFrame())


def _frame(**overrides: Any) -> pl.DataFrame:
    row: dict[str, Any] = {
        "instrument_id": 1,
        "open": 10.0,
        "high": 10.0,
        "low": 10.0,
        "close": 10.0,
        "pre_close": 9.0,
        "volume": 100.0,
        "amount": 1000.0,
        "is_suspended": False,
    }
    row.update(overrides)
    return pl.DataFrame({key: [value] for key, value in row.items()})


def _load(frames: dict[str, pl.DataFrame], instrument_ids: list[int]) -> dict[int, Any]:
    owner = cast(
        PaperAutoFollowExecutor, SimpleNamespace(_lake_query=_FakeLake(frames))
    )
    # Only ``self._lake_query`` is read, so a stub owner is enough.
    return PaperAutoFollowExecutor._load_execution_bars(
        owner, QueryClock.post_close(date(2026, 12, 17)), instrument_ids
    )


def test_execution_bars_read_equity_limits_from_lake_columns() -> None:
    bars = _load(
        {"eq_bar_daily": _frame(up_limit=9.9, down_limit=8.1)},
        [1],
    )
    assert (bars[1].limit_up, bars[1].limit_down) == (9.9, 8.1)


def test_execution_bars_derive_etf_limits_from_pre_close_and_limit_pct() -> None:
    bars = _load(
        {
            "etf_bar_daily": _frame(
                instrument_id=2, pre_close=1.234, price_limit_rate=0.10
            )
        },
        [2],
    )
    assert (bars[2].limit_up, bars[2].limit_down) == (1.357, 1.111)


def test_execution_bars_default_a_missing_etf_limit_pct_to_ten_percent() -> None:
    # A missing ratio must not silently switch limit interception off.
    bars = _load({"etf_bar_daily": _frame(instrument_id=2, pre_close=2.0)}, [2])
    assert (bars[2].limit_up, bars[2].limit_down) == (2.2, 1.8)


def test_etf_limits_round_half_up_to_the_exchange_tick() -> None:
    # 0.205 * 0.9 = 0.1845: the exchange limit-down is 0.185. A binary-float
    # round gives 0.184, so a locked limit-down bar never matches its own limit.
    assert etf_price_limits(0.205, 0.10) == (0.226, 0.185)
    assert etf_price_limits(0.235, 0.10) == (0.259, 0.212)
    assert etf_price_limits(0.475, 0.10) == (0.523, 0.428)
    assert math.isnan(etf_price_limits(math.nan, 0.10)[0])


@pytest.mark.parametrize("ratio", [0.10, 0.20, 0.30])
def test_etf_limit_expression_matches_the_rule_on_every_tick(ratio: float) -> None:
    prices = [tick / 1000.0 for tick in range(1, 20_001)]
    frame = pl.DataFrame({"pre_close": prices, "limit_pct": ratio})
    up, down = etf_limit_expr(pl.col("pre_close"), pl.col("limit_pct"))

    derived = frame.select(up.alias("limit_up"), down.alias("limit_down")).rows()

    assert derived == [etf_price_limits(price, ratio) for price in prices]


def test_execution_bars_recognise_a_limit_down_on_a_rounding_tie() -> None:
    bars = _load(
        {
            "etf_bar_daily": _frame(
                instrument_id=2,
                open=0.185,
                high=0.185,
                low=0.185,
                close=0.185,
                pre_close=0.205,
                price_limit_rate=0.10,
            )
        },
        [2],
    )
    # The one-word bar sits on its own limit-down, so the matcher defers a sell.
    assert bars[2].limit_down == bars[2].close
    # One tick below the real limit-up (0.523 after 0.475) is not at the limit.
    bars = _load(
        {
            "etf_bar_daily": _frame(
                instrument_id=2, pre_close=0.475, price_limit_rate=0.10
            )
        },
        [2],
    )
    assert bars[2].limit_up == 0.523


def test_backtest_etf_bars_carry_the_same_exchange_limits() -> None:
    frame = pl.DataFrame(
        {"pre_close": [0.205, 0.475], "price_limit_rate": [0.10, 0.10]}
    )

    limits = frame.with_columns(
        _asset_bar_expressions(frame, asset_class="etf")
    ).select("limit_up", "limit_down")

    assert limits.rows() == [(0.226, 0.185), (0.523, 0.428)]


def test_execution_bars_without_equity_limits_stay_unset_and_are_logged() -> None:
    from ditto_platform.foundation import logger

    # An unknown limit cannot be intercepted, so it must at least be visible.
    warnings: list[dict[str, object]] = []
    sink_id = logger.add(
        lambda msg: warnings.append(dict(msg.record["extra"])),
        level="WARNING",
    )
    try:
        bars = _load({"eq_bar_daily": _frame(up_limit=None, down_limit=None)}, [1])
    finally:
        logger.remove(sink_id)

    assert (bars[1].limit_up, bars[1].limit_down) == (None, None)
    assert any(
        w.get("event") == "wave2_execution_bars_missing_limits"
        and w.get("instrument_count") == 1
        and w.get("instrument_ids") == [1]
        for w in warnings
    )


def test_limit_up_one_word_bar_defers_a_buy_through_the_paper_matcher(
    tmp_path: Path,
) -> None:
    database = tmp_path / "paper.db"
    seed_paper_account_and_session(database)
    bars = _load(
        {
            "eq_bar_daily": _frame(
                instrument_id=600519,
                open=9.9,
                high=9.9,
                low=9.9,
                close=9.9,
                up_limit=9.9,
                down_limit=8.1,
            )
        },
        [600519],
    )
    binding = PaperAutoFollowBinding(
        account_id="paper-account-1",
        strategy_id="strategy-1",
        auto_follow=True,
        updated_at=datetime(2026, 8, 28, tzinfo=UTC),
    )

    with (
        SqlitePaperSessionStore(str(database)) as store,
        SqliteAccountEventJournal(str(database)) as journal,
    ):
        # Trade on Monday, settle on Tuesday.
        owner = cast(
            PaperAutoFollowExecutor,
            SimpleNamespace(
                _account_journal=journal,
                _operate_paper=OperatePaperSession(
                    store=store, account_journal=journal
                ),
                _reference_store=SimpleNamespace(
                    is_trading_day=lambda day: (
                        day in {date(2026, 8, 31), date(2026, 9, 1)}
                    ),
                    next_trading_day=lambda day: date(2026, 9, 1),
                ),
            ),
        )
        counts = PaperAutoFollowExecutor._execute_planned_orders(
            owner,
            session_id="paper-session-1",
            binding=binding,
            pkg_signal_date=date(2026, 8, 28),
            clock=QueryClock.post_close(date(2026, 8, 31)),
            order_batches=(("buy", [(600519, 100)]),),
            bars=bars,
            inst_meta={},
        )
        results = [
            execution.result for execution in store.list_executions("paper-session-1")
        ]

    assert counts == (0, 1, 0)
    assert [(result.status.value, result.reason) for result in results] == [
        ("deferred", "limit_up_no_buy")
    ]
