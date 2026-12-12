"""Forward Paper consumes Lake v2 ETF bars and dated rules under QueryClock."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.manual_sizing_context import (
    ManualSizingContextBuilder,
    ManualSizingQuery,
)
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs
from ditto_kernel.identity import InstrumentId
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_etf_bars,
)
from packages.application.tests.unit.process.execution.test_manual_sizing_unit import (
    _AccountBaselineQuery,
    _baseline,
    _MarketQuery,
)

CUTOFF = datetime(2026, 1, 13, 8, tzinfo=UTC)  # 16:00 Asia/Shanghai
IID_1 = 2_000_001
IID_2 = 2_000_002


def seed_etf_paper_lake(
    tmp_path: Path,
    *,
    day_14_close: float = 10.0,
    day_14_suspend_first: bool = False,
    calendar_gap_day: date | None = None,
    name: str = "paper_lake",
) -> tuple[LakeV2Fixture, str]:
    """Seed an isolated Lake v2 ETF fixture covering 2026-01-12..2026-01-20."""
    fx = build_lake_fixture(tmp_path, name=name)
    all_days = pl.date_range(date(2026, 1, 5), date(2026, 1, 23), eager=True).to_list()
    if calendar_gap_day is not None:
        entries = [
            (day, day.isoweekday() <= 5) for day in all_days if day != calendar_gap_day
        ]
        fx.store.upsert_trading_calendar("SSE", entries)
        open_days = [day for day, is_open in entries if is_open]
    else:
        open_days = seed_weekday_calendar(fx.store, date(2026, 1, 5), date(2026, 1, 23))

    seed_instruments(
        fx.store,
        [IID_1, IID_2],
        asset_class="etf",
        list_dates={IID_1: date(2020, 1, 1), IID_2: date(2020, 1, 1)},
        ts_codes={IID_1: "510300.SH", IID_2: "510500.SH"},
    )
    rows: list[dict[str, object]] = []
    for day in open_days:
        if day < date(2026, 1, 12) or day > date(2026, 1, 16):
            continue
        for iid in (IID_1, IID_2):
            is_day_14 = day == date(2026, 1, 14)
            close = day_14_close if is_day_14 else 10.0
            suspended = is_day_14 and day_14_suspend_first and iid == IID_1
            rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "open": close,
                    "high": max(close, 10.2),
                    "low": min(close, 9.9),
                    "close": close,
                    "pre_close": 10.0,
                    "volume": 0.0 if suspended else 1_000_000.0,
                    "amount": 0.0 if suspended else 1_000_000.0,
                    "limit_pct": 0.10,
                }
            )
    write_etf_bars(fx.writer, pl.DataFrame(rows))
    return fx, fx.lake_market.version_id("etf_daily")


@pytest.mark.integration
def test_forward_paper_reads_lake_execution_bars_and_rules(tmp_path: Path) -> None:
    fx, identity = seed_etf_paper_lake(tmp_path)
    paper = PublishedPaperInputs(
        fx.lake_market, identity, day="2026-01-13", cutoff=CUTOFF
    )
    market = paper.market(IID_1)
    assert (market.close, market.prev_close, market.volume, market.amount) == (
        10.0,
        10.0,
        1_000_000.0,
        1_000_000.0,
    )
    assert (market.limit_up, market.limit_down) == (11.0, 9.0)
    assert market.source_snapshot_id == identity
    rules = paper.rules(IID_1)
    assert rules.commission_rate == 0.0001
    assert rules.min_commission == 0.0
    assert rules.order_types_supported == ("market", "limit")
    assert paper.settlement_date(1) == "2026-01-14"
    assert paper.prices()[InstrumentId(IID_1)] == 10
    paper.assert_usable()


@pytest.mark.integration
@pytest.mark.pit
def test_forward_manual_sizing_reads_lake_etf_bars_and_rules(tmp_path: Path) -> None:
    fx, identity = seed_etf_paper_lake(tmp_path)
    builder = ManualSizingContextBuilder(
        account_query=_AccountBaselineQuery(replace(_baseline(), positions=())),
        market_query=_MarketQuery(pl.DataFrame()),
        lake_market=fx.lake_market,
    )
    contexts = builder.build(
        ManualSizingQuery(
            account_id="paper-a",
            strategy_id="strategy-a",
            signal_date="2026-01-13",
            instrument_ids=(IID_1,),
            data_version_id=identity,
            knowledge_cutoff=CUTOFF,
        )
    )
    context = contexts.contexts[IID_1]
    assert context.reference_price == 10.0
    assert context.tradability_reason is None


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("failure", ["future_cutoff", "date", "identity", "calendar"])
def test_paper_rejects_non_current_or_incomplete_lake_inputs(
    tmp_path: Path, failure: str
) -> None:
    fx, identity = seed_etf_paper_lake(
        tmp_path,
        calendar_gap_day=date(2026, 1, 14) if failure == "calendar" else None,
    )
    # Pre-close cutoff on 2026-01-13 (14:00 Asia/Shanghai = 06:00 UTC) must fail closed.
    cutoff = (
        datetime(2026, 1, 13, 6, 0, tzinfo=UTC)
        if failure == "future_cutoff"
        else CUTOFF
    )

    def read_inputs() -> None:
        paper = PublishedPaperInputs(
            fx.lake_market,
            identity,
            day="2025-01-13" if failure == "date" else "2026-01-13",
            cutoff=cutoff,
        )
        paper.market(999 if failure == "identity" else IID_1)
        paper.rules(IID_1)
        paper.settlement_date(1)

    with pytest.raises(AppProcessError):
        read_inputs()
