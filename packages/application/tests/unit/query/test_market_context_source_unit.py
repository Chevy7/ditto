"""Lake v2 + QueryClock market-context source tests."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.market_context_source import PublishedMarketContextSource
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_index_bars,
)


def _pit_context(cutoff: datetime) -> PITQueryContext:
    return PITQueryContext(
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        source_snapshots=(
            DatasetSnapshot(
                dataset_id="eq_bar_daily",
                dataset_version="lake",
                source_snapshot_ids=("lake:eq_bar_daily:gen-1",),
                created_at=cutoff,
            ),
        ),
    )


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_source_excludes_future_rows_and_computes_core_facts(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 7, 1), date(2026, 9, 5))
    seed_instruments(
        fx.reference_store,
        [300001, 300002],
        asset_class="index",
        ts_codes={300001: "000300.SH", 300002: "000852.SH"},
    )
    # 21 consecutive calendar days ending 2026-08-31 + 1 future sentinel on 2026-09-01
    index_days = [date(2026, 8, 11) + timedelta(days=i) for i in range(21)]
    future_day = date(2026, 9, 1)
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [300001] * 22 + [300002] * 22,
                "trade_date": [*index_days, future_day, *index_days, future_day],
                "close": (
                    [100.0 + i for i in range(21)]
                    + [999_999.0]
                    + [200.0 + 2 * i for i in range(21)]
                    + [999_999.0]
                ),
            }
        ),
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 1],
                "trade_date": [
                    date(2026, 8, 31),
                    date(2026, 8, 31),
                    date(2026, 8, 31),
                    future_day,
                ],
                "close": [11.0, 9.0, 12.0, 999.0],
                "pre_close": [10.0, 10.0, 10.0, 11.0],
            }
        ),
    )
    fx.writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["PMI", "PMI", "PMI"],
                "obs_date": [date(2026, 7, 31), date(2026, 8, 31), date(2026, 9, 1)],
                "period_end_date": [
                    date(2026, 7, 31),
                    date(2026, 8, 31),
                    date(2026, 9, 1),
                ],
                "available_date": [
                    date(2026, 7, 31),
                    date(2026, 8, 31),
                    date(2026, 9, 2),
                ],
                "value": [50.0, 52.0, 999.0],
                "frequency": ["monthly", "monthly", "monthly"],
            }
        ),
        partition_key="all",
    )

    # 2026-08-31 16:00 Asia/Shanghai == 2026-08-31 08:00 UTC -> POST_CLOSE(2026-08-31)
    facts = PublishedMarketContextSource(fx.lake_market).load(
        _pit_context(datetime(2026, 8, 31, 8, 0, tzinfo=UTC))
    )

    observations = {item.name: item for item in facts.metrics}
    assert observations["a_share_breadth"].observed_on == date(2026, 8, 31)
    assert observations["a_share_breadth"].observation_count == 3
    assert observations["benchmark_return_20d"].observed_on == date(2026, 8, 31)
    assert observations["benchmark_return_20d"].observation_count == 21
    assert observations["small_cap_return_20d"].observation_count == 21
    assert observations["large_cap_return_20d"].observed_on == date(2026, 8, 31)
    assert observations["macro_trend_score"].observed_on == date(2026, 8, 31)
    assert observations["macro_trend_score"].observation_count == 2
    assert facts.regime_input.advancing_count == 2
    assert facts.regime_input.declining_count == 1
    assert facts.regime_input.universe_count == 3
    assert facts.regime_input.benchmark_return_20d == pytest.approx(0.20)
    assert facts.regime_input.small_cap_return_20d == pytest.approx(0.20)
    assert facts.regime_input.realized_volatility_20d is not None
    assert facts.regime_input.macro_trend_score == pytest.approx(0.04)
    # Future sentinel on 2026-09-01 did not leak into any metric.
    assert facts.regime_input.benchmark_return_20d is not None
    assert facts.regime_input.benchmark_return_20d < 1.0


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_global_index_feeds_pit_safe_return_without_future_leak(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 25), date(2026, 9, 5))
    seed_instruments(
        fx.reference_store,
        [310001, 310002],
        asset_class="index",
        ts_codes={310001: "SPX", 310002: "IXIC"},
    )
    fx.writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [310001, 310001, 310002],
                "trade_date": [
                    date(2026, 8, 28),
                    date(2026, 8, 31),
                    date(2026, 8, 28),
                ],
                "available_date": [
                    date(2026, 8, 31),
                    date(2026, 9, 1),
                    date(2026, 8, 31),
                ],
                "open": [5450.0, 9900.0, 17600.0],
                "high": [5520.0, 9999.0, 17650.0],
                "low": [5440.0, 9800.0, 17450.0],
                "close": [5500.0, 9999.0, 17500.0],
                "pre_close": [5435.0, 5500.0, 17588.0],
                "change_rate": [0.012, 0.80, -0.005],
            }
        ),
        partition_key="2026",
    )
    fx.writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_10Y", "US_10Y"],
                "series_id": ["DGS10", "DGS10"],
                "obs_date": [date(2026, 8, 28), date(2026, 8, 31)],
                "available_date": [date(2026, 8, 31), date(2026, 9, 1)],
                "realtime_start": [date(2026, 8, 28), date(2026, 8, 31)],
                "value": [4.15, 99.0],
                "is_pit_revised": [True, True],
                "frequency": ["daily", "daily"],
                "unit": ["percent", "percent"],
            }
        ),
        partition_key="all",
    )

    # At POST_CLOSE(2026-08-31): US rows from 2026-08-28 are visible (next CN
    # trading day is 2026-08-31), while US 2026-08-31 (0.80 sentinel) is NOT
    # yet visible until PRE_OPEN(2026-09-01).
    facts = PublishedMarketContextSource(fx.lake_market).load(
        _pit_context(datetime(2026, 8, 31, 8, 0, tzinfo=UTC))
    )

    # PIT-visible global benchmark return feeds global_return_1d with zero leak.
    assert facts.regime_input.global_return_1d == pytest.approx(0.012)
    assert "global_return_1d" not in facts.regime_input.declared_missing_inputs
    assert facts.regime_input.benchmark_return_20d is None
    assert facts.regime_input.macro_trend_score is None

    by_name = {m.name: m for m in facts.metrics}
    assert by_name["global_index_spx_close"].value == pytest.approx(5500.0)
    assert by_name["global_index_spx_close"].trend == "rising"
    assert by_name["global_index_ixic_close"].value == pytest.approx(17500.0)
    assert by_name["global_index_ixic_close"].trend == "falling"
    assert by_name["fred_dgs10"].value == pytest.approx(4.15)


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_source_declares_missing_inputs_when_lake_empty(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 1), date(2026, 9, 5))

    facts = PublishedMarketContextSource(fx.lake_market).load(
        _pit_context(datetime(2026, 8, 31, 8, 0, tzinfo=UTC))
    )

    assert facts.regime_input.advancing_count is None
    assert facts.regime_input.benchmark_return_20d is None
    assert "advancing_count" in facts.regime_input.declared_missing_inputs
    assert "benchmark_return_20d" in facts.regime_input.declared_missing_inputs
    assert facts.metrics == ()


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_source_wraps_lake_io_failure() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.bars.side_effect = OSError("disk unavailable")

    with pytest.raises(AppQueryError, match="failed closed"):
        PublishedMarketContextSource(lake_market).load(
            _pit_context(datetime(2026, 8, 31, 8, 0, tzinfo=UTC))
        )


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_source_clamps_extreme_early_cutoff_without_future_leakage(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 1), date(2026, 9, 5))
    # Future sentinel bars after the early cutoff must not leak when start clamps.
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1001],
                "trade_date": [date(2026, 8, 31)],
                "close": [10.8],
                "pre_close": [10.0],
            }
        ),
    )
    seed_instruments(
        fx.reference_store,
        [300001],
        asset_class="index",
        ts_codes={300001: "000300.SH"},
    )
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [date(2026, 8, 31)],
                "close": [4000.0],
            }
        ),
    )

    early_cutoff = datetime(1, 2, 24, 0, 0, tzinfo=UTC)
    context = PITQueryContext(
        as_of=datetime(340, 4, 7, 2, 9, 34, tzinfo=UTC),
        knowledge_cutoff=datetime(186, 1, 1, 0, 0, tzinfo=UTC),
        publication_cutoff=early_cutoff,
        source_snapshots=(
            DatasetSnapshot(
                dataset_id="eq_bar_daily",
                dataset_version="lake",
                source_snapshot_ids=("lake:eq_bar_daily:gen-1",),
                created_at=early_cutoff,
            ),
        ),
    )

    facts = PublishedMarketContextSource(fx.lake_market).load(context)

    assert facts.metrics == ()
    assert facts.regime_input.advancing_count is None
    assert facts.regime_input.benchmark_return_20d is None
    assert facts.regime_input.publication_cutoff == early_cutoff


@pytest.mark.unit
@pytest.mark.pit
def test_market_context_global_return_falls_back_to_close_over_pre_close(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 25), date(2026, 9, 5))
    seed_instruments(
        fx.reference_store,
        [310001],
        asset_class="index",
        ts_codes={310001: "SPX"},
    )
    fx.writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [310001],
                "trade_date": [date(2026, 8, 28)],
                "available_date": [date(2026, 8, 31)],
                "open": [5000.0],
                "high": [5100.0],
                "low": [4990.0],
                "close": [5100.0],
                "pre_close": [5000.0],
                "change_rate": pl.Series([None], dtype=pl.Float64),
            }
        ),
        partition_key="2026",
    )

    facts = PublishedMarketContextSource(fx.lake_market).load(
        _pit_context(datetime(2026, 8, 31, 8, 0, tzinfo=UTC))
    )

    assert facts.regime_input.global_return_1d == pytest.approx(0.02)
