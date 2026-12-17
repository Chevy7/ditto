"""Wave 2 execution bars must carry exchange price limits (local-201 S1A)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal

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
        Wave2EodSignalAutomation, SimpleNamespace(_lake_query=_FakeLake(frames))
    )
    # Only ``self._lake_query`` is read, so a stub owner is enough.
    return Wave2EodSignalAutomation._load_execution_bars(
        owner, date(2026, 12, 17), instrument_ids
    )


def test_execution_bars_read_equity_limits_from_lake_columns() -> None:
    bars = _load(
        {"equity_daily": _frame(up_limit=9.9, down_limit=8.1)},
        [1],
    )
    assert (bars[1].limit_up, bars[1].limit_down) == (9.9, 8.1)


def test_execution_bars_derive_etf_limits_from_pre_close_and_limit_pct() -> None:
    bars = _load(
        {"etf_daily": _frame(instrument_id=2, pre_close=1.234, limit_pct=0.10)},
        [2],
    )
    assert (bars[2].limit_up, bars[2].limit_down) == (1.357, 1.111)


def test_execution_bars_default_a_missing_etf_limit_pct_to_ten_percent() -> None:
    # A missing ratio must not silently switch limit interception off.
    bars = _load({"etf_daily": _frame(instrument_id=2, pre_close=2.0)}, [2])
    assert (bars[2].limit_up, bars[2].limit_down) == (2.2, 1.8)


def test_execution_bars_without_equity_limits_stay_unset_and_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # An unknown limit cannot be intercepted, so it must at least be visible.
    with caplog.at_level(
        logging.WARNING,
        logger="ditto_application.processes.execution.wave2_signal_automation",
    ):
        bars = _load({"equity_daily": _frame(up_limit=None, down_limit=None)}, [1])

    assert (bars[1].limit_up, bars[1].limit_down) == (None, None)
    assert "limit interception is off for 1 instrument(s): [1]" in caplog.text


def test_limit_up_one_word_bar_defers_a_buy_through_the_paper_matcher(
    tmp_path: Path,
) -> None:
    database = tmp_path / "paper.db"
    seed_paper_account_and_session(database)
    bars = _load(
        {
            "equity_daily": _frame(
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
        # ``_execute_planned_orders`` only reads these two collaborators.
        owner = cast(
            Wave2EodSignalAutomation,
            SimpleNamespace(
                _operate_paper=OperatePaperSession(
                    store=store, account_journal=journal
                ),
                _next_session_date=lambda day: day + timedelta(days=1),
            ),
        )
        counts = Wave2EodSignalAutomation._execute_planned_orders(
            owner,
            session_id="paper-session-1",
            binding=binding,
            pkg_signal_date=date(2026, 8, 28),
            trade_date=date(2026, 8, 31),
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
