"""Unit tests for ETFCandidateQuery dated reference observations & Lake fallback."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.etf_candidates import ETFCandidateQuery
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_weekday_calendar,
    write_etf_bars,
)


def _setup_query(tmp_path: Path) -> tuple[ETFCandidateQuery, LakeV2Fixture, SQLitePool]:
    fx = build_lake_fixture(tmp_path, name="etf_candidates_unit")
    seed_weekday_calendar(fx.reference_store, date(2025, 5, 1), date(2026, 9, 30))
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2012, 5, 28),
                is_active=True,
                etf_category="A股宽基",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2_000_002,
                vendor_code="513100.SH",
                ticker="513100",
                name="跨境纳指ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="跨境股票",
                settlement_cycle=0,
                price_limit_rate=0.10,
            ),
        ]
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            [
                {
                    "instrument_id": 2_000_001,
                    "ts_code": "510300.SH",
                    "trade_date": date(2026, 5, 20),
                    "close": 4.2,
                    "amount": 500_000.0,
                    "unit_nav": 4.18,
                    "nav_as_of_date": date(2026, 5, 20),
                    "nav_available_date": date(2026, 5, 20),
                }
            ]
        ),
    )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    metadata = MetadataService(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_query=fx.lake_query,
        sqlite_client=SQLiteClient(pool),
        cache=DataCache(),
    )
    return ETFCandidateQuery(metadata, fx.lake_market), fx, pool


def _write_reference_meta(fx: LakeV2Fixture, rows: list[dict[str, object]]) -> None:
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        rows,
        schema={
            "instrument_id": pl.Int64,
            "field": pl.String,
            "value": pl.String,
            "unit": pl.String,
            "observed_on": pl.String,
            "published_at": pl.String,
            "effective_from": pl.String,
            "effective_to": pl.String,
            "source": pl.String,
            "source_snapshot_id": pl.String,
        },
    ).write_parquet(meta_dir / "etf_reference.parquet")


@pytest.mark.unit
@pytest.mark.pit
def test_dated_reference_snapshots_enforce_cutoff_and_half_open_validity(
    tmp_path: Path,
) -> None:
    """Recorded reference snapshots fail closed before cutoff and obey PIT validity."""
    query, fx, pool = _setup_query(tmp_path)
    try:
        rows: list[dict[str, object]] = [
            # Visible snapshot at 2026-09-01T08:00:00Z
            {
                "instrument_id": 2_000_001,
                "field": "tracking_index",
                "value": "000300.SH",
                "unit": "index",
                "observed_on": "2026-09-01",
                "published_at": "2026-09-01T08:00:00Z",
                "effective_from": "2026-09-01",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:signal",
            },
            # Expired half-open interval (effective_to == asof -> excluded)
            {
                "instrument_id": 2_000_001,
                "field": "management_fee",
                "value": "0.9",
                "unit": "%/year",
                "observed_on": "2026-01-01",
                "published_at": "2026-09-01T08:00:00Z",
                "effective_from": "2026-01-01",
                "effective_to": "2026-09-01",
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:signal",
            },
            # Active replacement interval
            {
                "instrument_id": 2_000_001,
                "field": "management_fee",
                "value": "0.5",
                "unit": "%/year",
                "observed_on": "2026-09-01",
                "published_at": "2026-09-01T08:00:00Z",
                "effective_from": "2026-09-01",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:signal",
            },
            # Future sentinel observation inside same snapshot (observed_on > asof)
            {
                "instrument_id": 2_000_001,
                "field": "aum",
                "value": "999999999",
                "unit": "CNY",
                "observed_on": "2026-09-02",
                "published_at": "2026-09-01T08:00:00Z",
                "effective_from": "2026-09-02",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:signal",
            },
            # Future snapshot published after cutoff
            {
                "instrument_id": 2_000_001,
                "field": "tracking_index",
                "value": "000300.SH",
                "unit": "index",
                "observed_on": "2026-09-02",
                "published_at": "2026-09-03T07:00:00Z",
                "effective_from": "2026-09-02",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:future",
            },
        ]
        _write_reference_meta(fx, rows)

        visible_snaps = query.snapshots(cutoff="2026-09-01T09:00:00Z")
        assert "snapshot:recorded:signal" in visible_snaps
        assert "snapshot:recorded:future" not in visible_snaps

        with pytest.raises(AppQueryError, match="future at cutoff"):
            query.list_candidates(
                asof="2026-09-01",
                cutoff="2026-09-01T09:00:00Z",
                source_snapshot_id="snapshot:recorded:future",
            )

        candidates = query.list_candidates(
            asof="2026-09-01",
            cutoff="2026-09-01T09:00:00Z",
            source_snapshot_id="snapshot:recorded:signal",
            exposure="000300.SH",
        )
        assert [c.ticker for c in candidates] == ["510300"]
        fields = candidates[0].fields
        assert fields["tracking_index"].value == "000300.SH"
        assert fields["tracking_index"].published_at == "2026-09-01T08:00:00Z"
        assert fields["management_fee"].value == pytest.approx(0.5)
        # Future sentinel observed_on=2026-09-02 must NOT leak at asof=2026-09-01.
        assert fields["aum"].value is None
        assert fields["aum"].missing_reason == "no_observation"
        assert fields["custody_fee"].missing_reason == "no_observation"
    finally:
        pool.close_all()


@pytest.mark.unit
@pytest.mark.pit
def test_recorded_reference_tracking_and_lake_fallback(tmp_path: Path) -> None:
    """Recorded 252-return series compute tracking; Lake fallback stays intact."""
    query, fx, pool = _setup_query(tmp_path)
    try:
        tracking_days: list[date] = []
        cursor = date(2026, 5, 20)
        while len(tracking_days) < 253:
            if cursor.weekday() < 5:
                tracking_days.append(cursor)
            cursor -= timedelta(days=1)
        tracking_days.reverse()

        rows: list[dict[str, object]] = [
            {
                "instrument_id": 2_000_001,
                "field": "tracking_index",
                "value": "000300.SH",
                "unit": "index",
                "observed_on": "2025-01-01",
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": "2025-01-01",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:etf-system",
            },
            {
                "instrument_id": 2_000_002,
                "field": "tracking_index",
                "value": "NDX",
                "unit": "index",
                "observed_on": "2025-01-01",
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": "2025-01-01",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:etf-system",
            },
            {
                "instrument_id": 2_000_002,
                "field": "asset_class",
                "value": "跨境股票",
                "unit": "text",
                "observed_on": "2026-01-01",
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": "2026-01-01",
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:etf-system",
            },
        ]
        rows.extend(
            {
                "instrument_id": 2_000_001,
                "field": field,
                "value": str(100 * 1.01**idx),
                "unit": unit,
                "observed_on": day.isoformat(),
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": day.isoformat(),
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": "snapshot:recorded:etf-system",
            }
            for idx, day in enumerate(tracking_days)
            for field, unit in (
                ("nav_total_return", "CNY:nav_total_return"),
                ("benchmark_total_return", "CNY:index_total_return:000300.SH"),
            )
        )
        _write_reference_meta(fx, rows)

        domestic = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id="snapshot:recorded:etf-system",
            exposure="000300.SH",
        )
        assert len(domestic) == 1
        assert domestic[0].tracking is not None
        assert domestic[0].tracking.status == "reference_only"
        assert domestic[0].tracking.reason == "RECORDED_REFERENCE_ONLY"
        assert domestic[0].tracking.tracking_deviation_rate == pytest.approx(0.0)
        assert domestic[0].tracking.tracking_error_rate == pytest.approx(0.0)

        cross_border = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id="snapshot:recorded:etf-system",
            asset_exposure="跨境股票",
        )
        assert [c.ticker for c in cross_border] == ["513100"]
        assert cross_border[0].tracking is not None
        assert cross_border[0].tracking.status == "unavailable"

        # Lake v2 generation snapshot still uses Lake bars cleanly.
        lake_snap = fx.lake_market.version_id("etf_daily")
        lake_candidates = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id=lake_snap,
            search="510300",
        )
        assert [c.ticker for c in lake_candidates] == ["510300"]
        assert lake_candidates[0].fields["price_close"].value == pytest.approx(4.2)
    finally:
        pool.close_all()


def test_etf_candidates_validate_cutoff_handles_sub_1000_years_and_overflow() -> None:
    """Cutoff validation pads sub-1000 years and wraps extreme-year timezone shifts."""
    from datetime import UTC, datetime

    from ditto_application.exceptions import AppQueryError
    from ditto_application.queries.etf_candidates import _validate_cutoff
    from ditto_data.services.lake_market import clock_from_cutoff

    parsed = _validate_cutoff("0907-02-25T16:35:07Z")
    assert parsed == datetime(907, 2, 25, 16, 35, 7, tzinfo=UTC)

    with pytest.raises(AppQueryError, match="canonical UTC"):
        _validate_cutoff("907-02-25T16:35:07Z")

    with pytest.raises(ValueError, match="out of range"):
        clock_from_cutoff(datetime(9999, 12, 31, 20, 0, 0, tzinfo=UTC))
