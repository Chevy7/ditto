"""Lake v2 + QueryClock adapter tests for technical analysis source."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.technical_analysis_source import (
    PublishedTechnicalAnalysisSource,
)
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.identity import InstrumentId
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)


def _pit_context(
    cutoff: datetime,
    dataset: str = "eq_bar_daily",
    version: str = "lake:eq_bar_daily:gen-1",
) -> PITQueryContext:
    return PITQueryContext(
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        source_snapshots=(
            DatasetSnapshot(
                dataset_id=dataset,
                dataset_version="lake",
                source_snapshot_ids=(version,),
                created_at=cutoff,
            ),
        ),
    )


@pytest.mark.pit
def test_source_reads_only_exact_instrument_and_pit_visible_rows(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 9, 1), date(2026, 9, 10))
    seed_instruments(fx.reference_store, [1_000_001, 1_000_002], asset_class="stock")
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_001, 1_000_002],
                "trade_date": [
                    date(2026, 9, 2),
                    date(2026, 9, 3),
                    date(2026, 9, 2),
                ],
                "open": [10.0, 999.0, 20.0],
                "high": [10.5, 999.0, 20.5],
                "low": [9.8, 999.0, 19.8],
                "close": [10.2, 999.0, 20.2],
                "volume": [1000.0, 1000.0, 2000.0],
                "amount": [10_200.0, 999_000.0, 40_400.0],
                "adj_factor": [1.5, 1.5, 2.0],
            }
        ),
    )

    # POST_CLOSE(2026-09-02) = 15:00 Asia/Shanghai = 07:00 UTC ->
    # 08:00 UTC sees 09-02 only.
    source = PublishedTechnicalAnalysisSource(fx.lake_market)
    bars = source.load(
        _pit_context(datetime(2026, 9, 2, 8, 0, tzinfo=UTC)),
        instrument_id=InstrumentId(1_000_001),
        instrument_code="000001.SH",
    )

    assert len(bars) == 1
    assert bars[0].close == pytest.approx(10.2)
    assert bars[0].adjustment_factor == pytest.approx(1.5)
    assert bars[0].suspended is False
    assert bars[0].source_snapshot_id.startswith("lake:eq_bar_daily:gen-")


@pytest.mark.pit
def test_source_routes_etf_instruments_and_respects_pre_open_cutoff(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 9, 1), date(2026, 9, 10))
    seed_instruments(fx.reference_store, [2_000_001], asset_class="etf")
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [2_000_001, 2_000_001],
                "trade_date": [date(2026, 9, 1), date(2026, 9, 2)],
                "close": [4.10, 99.0],
                "adj_factor": [1.25, 1.25],
            }
        ),
    )

    source = PublishedTechnicalAnalysisSource(fx.lake_market)
    # 09:00 Asia/Shanghai on 2026-09-02 == 01:00 UTC -> PRE_OPEN(2026-09-02):
    # only 2026-09-01 is visible; 2026-09-02 close is excluded!
    bars = source.load(
        _pit_context(
            datetime(2026, 9, 2, 1, 0, tzinfo=UTC),
            "etf_bar_daily",
            fx.lake_market.version_id("etf_bar_daily"),
        ),
        instrument_id=InstrumentId(2_000_001),
        instrument_code="510300.SH",
    )

    assert len(bars) == 1
    assert bars[0].close == pytest.approx(4.10)
    assert bars[0].source_snapshot_id == fx.lake_market.version_id("etf_bar_daily")
    assert bars[0].adjustment_factor == pytest.approx(1.25)


@pytest.mark.pit
def test_source_filters_window_and_skips_non_positive_ohlc(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 9, 1), date(2026, 9, 10))
    seed_instruments(fx.reference_store, [1_000_001], asset_class="stock")
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001] * 3,
                "trade_date": [
                    date(2026, 9, 1),
                    date(2026, 9, 2),
                    date(2026, 9, 3),
                ],
                "close": [10.0, 11.0, 12.0],
                "is_suspended": [False, True, False],
            }
        ),
    )

    source = PublishedTechnicalAnalysisSource(fx.lake_market)
    bars = source.load(
        _pit_context(datetime(2026, 9, 3, 8, 0, tzinfo=UTC)),
        instrument_id=InstrumentId(1_000_001),
        instrument_code="000001.SH",
        window=(date(2026, 9, 2), date(2026, 9, 3)),
    )

    assert [bar.close for bar in bars] == [11.0, 12.0]
    assert [bar.suspended for bar in bars] == [True, False]


@pytest.mark.pit
def test_source_wraps_lake_failure_as_app_query_error() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.reference_store.get_instrument.return_value = None
    lake_market.bars.side_effect = OSError("lake unreachable")

    with pytest.raises(AppQueryError, match="lake query failed"):
        PublishedTechnicalAnalysisSource(lake_market).load(
            _pit_context(datetime(2026, 9, 2, 8, 0, tzinfo=UTC)),
            instrument_id=InstrumentId(1_000_001),
            instrument_code="000001.SH",
        )
