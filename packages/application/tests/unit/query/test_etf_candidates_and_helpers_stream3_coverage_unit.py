"""Stream 3 coverage tests for ETFCandidateQuery and _lake_v2_helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_frames import (
    _coerce_dq_disposition,
    _coerce_dq_severity,
    _coerce_optional_date,
    get_instrument_master,
    latest_visible_date,
    list_visible_instrument_dq_anomalies,
    load_instrument_master,
    query_recent_with_fallback,
    resolve_default_clock,
    resolve_latest_watermark_clock,
    safe_int,
    subtract_years,
)
from ditto_application.queries.etf_candidates import (
    ETFCandidate,
    ETFCandidateQuery,
    ETFField,
    ETFTracking,
    TrackingLineage,
    _align_tracking_rows,
    _iso_date,
    _liquidity_from_observations,
    _non_negative_number,
    _parse_utc_timestamp,
    _sort_candidates,
    _tracking_units,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.services.metadata_service import MetadataService
from ditto_features.market_context.etf_rotation import (
    latest_visible_etf_nav,
    resolve_lagged_etf_premium,
)
from ditto_features.market_context.macro_quadrants import (
    count_limit_list_on_date,
    extract_fred_series,
    normalize_usd_billions,
    normalize_yield_decimal,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.scalars import finite_float as safe_float
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)

_REF_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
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
}


def _setup_etf_env(
    tmp_path: Path, name: str = "etf_s3"
) -> tuple[ETFCandidateQuery, LakeV2Fixture, SQLitePool]:
    fx = build_lake_fixture(tmp_path, name=name)
    seed_weekday_calendar(fx.reference_store, date(2025, 4, 1), date(2026, 9, 30))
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
                vendor_code="510500.SH",
                ticker="510500",
                name="中证500ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2013, 2, 6),
                is_active=True,
                etf_category="A股宽基",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2_000_003,
                vendor_code="510999.SH",
                ticker="510999",
                name="已退市ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2015, 1, 1),
                delist_date=date(2026, 1, 1),
                is_active=False,
                etf_category="A股宽基",
            ),
        ]
    )
    pool = SQLitePool(str(tmp_path / f"{name}_meta.sqlite"))
    metadata = MetadataService(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_query=fx.lake_query,
        sqlite_client=SQLiteClient(pool),
        cache=DataCache(),
    )
    return ETFCandidateQuery(metadata, fx.lake_market), fx, pool


def _write_ref_parquet(fx: LakeV2Fixture, rows: list[dict[str, object]]) -> None:
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=_REF_SCHEMA).write_parquet(
        meta_dir / "etf_reference.parquet"
    )


def _obs(
    iid: int,
    field: str,
    value: str,
    *,
    unit: str = "text",
    observed_on: str = "2026-05-20",
    published_at: str = "2026-05-21T08:00:00Z",
    effective_from: str = "2025-01-01",
    effective_to: str | None = None,
    source: str = "recorded",
    snapshot_id: str = "snapshot:recorded:s3",
) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "field": field,
        "value": value,
        "unit": unit,
        "observed_on": observed_on,
        "published_at": published_at,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "source": source,
        "source_snapshot_id": snapshot_id,
    }


def _trading_days_ending(end_day: date, count: int) -> list[date]:
    days: list[date] = []
    cur = end_day
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    return days


# ---------------------------------------------------------------------------
# _lake_v2_helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_lake_helpers_scalar_date_and_unit_normalizers() -> None:
    assert safe_float(None) is None
    assert safe_float(True) is None
    assert safe_float(42) == 42.0
    assert safe_float(float("nan")) is None
    assert safe_float("12.3") is None

    assert safe_int(None) is None
    assert safe_int(False) is None
    assert safe_int(7) == 7
    assert safe_int(7.9) == 7
    assert safe_int(float("inf")) is None
    assert safe_int("7") is None

    assert subtract_years(date(2024, 2, 29), 4) == date(2020, 2, 29)
    assert subtract_years(date(2024, 2, 29), 1) == date(2023, 2, 28)
    assert subtract_years(date(2026, 6, 2), 2) == date(2024, 6, 2)

    assert _coerce_optional_date(None) is None
    assert _coerce_optional_date("") is None
    assert _coerce_optional_date(date(2026, 6, 2)) == date(2026, 6, 2)
    assert _coerce_optional_date("2026-06-02T10:00:00Z") == date(2026, 6, 2)
    assert _coerce_optional_date("bad-date") is None

    assert _coerce_dq_severity("L1_REJECT_WRITE") == "L1_REJECT_WRITE"
    assert _coerce_dq_severity("L2_QUARANTINE_ROW") == "L2_QUARANTINE_ROW"
    assert _coerce_dq_severity("L3_DEGRADE_WITH_BADGE") == "L3_DEGRADE_WITH_BADGE"

    assert _coerce_dq_disposition("quarantined") == "quarantined"
    assert _coerce_dq_disposition("resolved") == "resolved"
    assert _coerce_dq_disposition("ignored") == "ignored"
    assert _coerce_dq_disposition("open") == "open"

    assert normalize_yield_decimal(4.2, "%") == pytest.approx(0.042)
    assert normalize_yield_decimal(0.042, "decimal") == pytest.approx(0.042)
    assert normalize_yield_decimal(4.2, "unknown_unit") == pytest.approx(0.042)
    assert normalize_yield_decimal(3.5, None) == pytest.approx(0.035)
    assert normalize_yield_decimal(0.035, None) == pytest.approx(0.035)

    assert normalize_usd_billions(7_000_000.0, unit="百万美元") == pytest.approx(7000.0)
    assert normalize_usd_billions(300.0, unit="十亿美元") == pytest.approx(300.0)
    assert normalize_usd_billions(7.5, unit="trillions") == pytest.approx(7500.0)
    assert normalize_usd_billions(
        500_000.0, series_id="WALCL", unit="other"
    ) == pytest.approx(500.0)
    assert normalize_usd_billions(
        250.0, series_id="RRPONTSYD", unit=None
    ) == pytest.approx(250.0)


@pytest.mark.unit
def test_lake_helpers_clocks_dq_nav_limits_dates_and_fallback(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="helpers_lake")
    d1, d2 = date(2026, 1, 5), date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 6, 10))
    seed_instruments(fx.reference_store, [1_000_001])

    assert get_instrument_master(fx.reference_store, 1_000_001) is not None
    assert (
        len(load_instrument_master(fx.reference_store, instrument_ids=[1_000_001])) == 1
    )

    assert (
        resolve_default_clock(fx.catalog_store, ("eq_bar_daily",), clock=None) is None
    )
    assert (
        resolve_latest_watermark_clock(
            fx.catalog_store, ("eq_bar_daily", "etf_bar_daily"), clock=None
        )
        is None
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {"instrument_id": [1_000_001], "trade_date": [d1], "close": [10.0]}
        ),
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {"instrument_id": [2_000_001], "trade_date": [d2], "close": [4.0]}
        ),
    )
    assert resolve_default_clock(
        fx.catalog_store, ("missing_ds", "eq_bar_daily"), clock=None
    ) == QueryClock.post_close(d1)
    assert resolve_latest_watermark_clock(
        fx.catalog_store,
        ("eq_bar_daily", "etf_bar_daily", "missing_ds"),
        clock=None,
    ) == QueryClock.post_close(d2)
    explicit = QueryClock.pre_open(d2)
    assert (
        resolve_latest_watermark_clock(
            fx.catalog_store, ("eq_bar_daily",), clock=explicit
        )
        == explicit
    )

    fallback_df = query_recent_with_fallback(
        fx.lake_query,
        "eq_bar_daily",
        clock=QueryClock.post_close(d2),
        lookback_days=10,
    )
    assert fallback_df.height == 1

    # DQ anomalies: PRE_OPEN hides same-day, POST_CLOSE hides future, bad ids skipped
    stub_store = MagicMock(spec=LakeCatalogStore)
    stub_store.list_instrument_dq_anomalies.return_value = [
        {
            "anomaly_id": 1,
            "trade_date": date(2026, 6, 1),
            "severity": "L1_REJECT_WRITE",
            "disposition": "resolved",
            "detected_at": "t1",
        },
        {
            "anomaly_id": 2,
            "trade_date": date(2026, 6, 2),
            "severity": "L3_DEGRADE_WITH_BADGE",
            "disposition": "ignored",
            "detected_at": "t2",
        },
        {
            "anomaly_id": None,
            "trade_date": date(2026, 6, 1),
            "severity": "L2_QUARANTINE_ROW",
            "disposition": "open",
        },
        {
            "anomaly_id": 3,
            "trade_date": "bad",
            "severity": "L2_QUARANTINE_ROW",
            "disposition": "open",
        },
    ]
    visible_pre = list_visible_instrument_dq_anomalies(
        stub_store,
        1_000_001,
        clock=QueryClock.pre_open(date(2026, 6, 2)),
        dispositions=frozenset({"open"}),
    )
    assert [row.anomaly_id for row in visible_pre] == [1]
    assert visible_pre[0].severity == "L1_REJECT_WRITE"
    assert visible_pre[0].disposition == "resolved"

    visible_post = list_visible_instrument_dq_anomalies(
        stub_store,
        1_000_001,
        clock=QueryClock.post_close(date(2026, 6, 1)),
        dispositions=frozenset({"open"}),
    )
    assert [row.anomaly_id for row in visible_post] == [1]

    assert latest_visible_etf_nav([{"nav_as_of_date": d2, "unit_nav": 0.0}]) == (
        None,
        None,
    )
    assert resolve_lagged_etf_premium(
        [{"nav_as_of_date": d1, "unit_nav": 4.0}],
        latest_close=4.2,
        latest_trade_date=d2,
        existing_lagged_premium=None,
    ) == (d1, pytest.approx(0.05))

    lim_df = pl.DataFrame(
        {"trade_date": [d2, d2, d2, d2], "limit_type": ["U", "D", "Z", "OTHER"]}
    )
    assert count_limit_list_on_date(lim_df, d1) == (0, 0, 0)
    assert count_limit_list_on_date(lim_df, d2) == (1, 1, 1)

    assert latest_visible_date(pl.DataFrame(), "trade_date") is None
    assert latest_visible_date(pl.DataFrame({"other": [1]}), "trade_date") is None
    assert (
        latest_visible_date(
            pl.DataFrame({"trade_date": [None]}, schema={"trade_date": pl.Date}),
            "trade_date",
        )
        is None
    )
    assert (
        latest_visible_date(pl.DataFrame({"trade_date": [d1, d2]}), "trade_date") == d2
    )
    assert extract_fred_series(pl.DataFrame(), series_id="DGS10").is_empty()


# ---------------------------------------------------------------------------
# ETFCandidateQuery
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_etf_candidates_helpers_units_and_sorting() -> None:
    lineage = TrackingLineage(
        source_snapshot_id="s1",
        calendar_shards=(("cal-2025", "2025-01-01", "2025-12-31"),),
    )
    assert lineage.calendar_snapshot_ids == ("cal-2025",)

    assert _parse_utc_timestamp(None) is None
    assert _parse_utc_timestamp(datetime(2026, 5, 20, 8, 0)) is None
    assert _parse_utc_timestamp(datetime(2026, 5, 20, 8, 0, tzinfo=UTC)) == datetime(
        2026, 5, 20, 8, 0, tzinfo=UTC
    )
    assert _parse_utc_timestamp("   ") is None
    assert _parse_utc_timestamp("not-a-ts") is None

    assert _iso_date(datetime(2026, 5, 20, 8, 0, tzinfo=UTC)) == "2026-05-20"
    assert _iso_date(date(2026, 5, 20)) == "2026-05-20"
    assert _iso_date("short") is None

    assert _non_negative_number(True) is None
    assert _non_negative_number("abc") is None
    assert _non_negative_number("-1.5") is None
    assert _non_negative_number("2.5") == pytest.approx(2.5)

    # Direct bad observed_on in _liquidity_from_observations & _align_tracking_rows
    liq_bad = _liquidity_from_observations([{"observed_on": "bad"}], ["2026-05-20"])
    assert liq_bad.missing_reason == "incomplete_20_session_window"
    align_bad = _align_tracking_rows(
        {
            "nav_total_return": [{"observed_on": "bad"}],
            "benchmark_total_return": [{"observed_on": "bad"}],
        },
        ["2026-05-20"],
    )
    assert align_bad == ("fund_and_benchmark_total_return_missing", 0)

    assert _tracking_units(
        [{"unit": "CNY:nav_total_return"}],
        [{"unit": "USD:index_total_return:000300.SH"}],
        "000300.SH",
        formal=False,
    ) == (None, "currency_or_benchmark_mismatch")
    assert _tracking_units(
        [{"unit": "CNY:wrong_prefix"}],
        [{"unit": "CNY:index_total_return:000300.SH"}],
        "000300.SH",
        formal=False,
    ) == (None, "currency_or_benchmark_mismatch")
    assert _tracking_units(
        [{"unit": "CNY:nav_total_return:valuation=07:00Z"}],
        [{"unit": "CNY:index_total_return:000300.SH:valuation=08:00Z"}],
        "000300.SH",
        formal=False,
    ) == (None, "valuation_time_not_aligned")
    assert _tracking_units(
        [{"unit": "CNY:nav_total_return"}],
        [{"unit": "CNY:index_total_return:000300.SH"}],
        "000300.SH",
        formal=True,
    ) == (None, "valuation_time_not_aligned")

    empty_f = ETFField(None, None, None, None, None, None, None, "no_observation")
    aum_hi = ETFField(500.0, "cny", "2026-05-20", "t", "s", "id", "ok", None)
    aum_lo = ETFField(100.0, "cny", "2026-05-20", "t", "s", "id", "ok", None)
    c_none = ETFCandidate(
        1, "510500", "B", "SSE", True, {"aum": empty_f}, tracking=None
    )
    c_hi = ETFCandidate(
        2,
        "510300",
        "A",
        "SSE",
        True,
        {"aum": aum_hi},
        tracking=ETFTracking("reference_only", None, 0.1, 0.8),
    )
    c_lo = ETFCandidate(
        3,
        "510100",
        "C",
        "SSE",
        True,
        {"aum": aum_lo},
        tracking=ETFTracking("reference_only", None, 0.1, 0.2),
    )
    assert [
        c.ticker for c in _sort_candidates([c_none, c_hi, c_lo], "tracking_error")
    ] == ["510100", "510300", "510500"]
    assert [c.ticker for c in _sort_candidates([c_none, c_lo, c_hi], "aum")] == [
        "510300",
        "510100",
        "510500",
    ]


@pytest.mark.unit
def test_etf_candidates_validation_corrupt_parquet_and_lake_bars(
    tmp_path: Path,
) -> None:
    query, fx, pool = _setup_etf_env(tmp_path, name="etf_val")
    try:
        with pytest.raises(AppQueryError, match="canonical UTC"):
            query.snapshots(cutoff="2026-05-21T08:00:00+08:00")
        with pytest.raises(AppQueryError, match="precede as-of"):
            query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-19T08:00:00Z",
                source_snapshot_id="s1",
            )
        with pytest.raises(AppQueryError, match="source snapshot is required"):
            query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-21T08:00:00Z",
                source_snapshot_id="",
            )
        with pytest.raises(AppQueryError, match="unsupported ETF sort field"):
            query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-21T08:00:00Z",
                source_snapshot_id="s1",
                sort_field="bogus",
            )

        # Missing parquet file, corrupt parquet, missing required columns
        assert query.snapshots(cutoff="2026-05-21T08:00:00Z") == []
        meta_dir = fx.root / "fixture_meta"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "etf_reference.parquet").write_bytes(b"corrupt-parquet-bytes")
        assert query.snapshots(cutoff="2026-05-21T08:00:00Z") == []
        pl.DataFrame({"only_col": [1]}).write_parquet(
            meta_dir / "etf_reference.parquet"
        )

        # Empty bars -> _load_recent_etf_bars returns {}
        empty_bars = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-21T08:00:00Z",
            source_snapshot_id="lake:etf_bar_daily:gen-1",
            search="510300",
        )
        assert [c.ticker for c in empty_bars] == ["510300"]
        assert empty_bars[0].fields["price_close"].missing_reason == "no_observation"

        # Seed 20 bars for 2_000_001 (daily_amount + aum + nav) and 1 bar for 2_000_002
        days_20 = _trading_days_ending(date(2026, 5, 20), 20)
        bar_rows: list[dict[str, object]] = [
            {
                "instrument_id": 2_000_001,
                "trade_date": d,
                "close": 4.2,
                "amount": 500_000.0,
            }
            for d in days_20
        ]
        bar_rows.append(
            {
                "instrument_id": 2_000_002,
                "trade_date": days_20[-1],
                "close": 5.5,
                "amount": 200_000.0,
            }
        )
        write_etf_bars(fx.writer, pl.DataFrame(bar_rows))
        fx.writer.write_partition(
            "etf_nav_daily",
            pl.DataFrame(
                [
                    {
                        "instrument_id": 2_000_001,
                        "trade_date": d,
                        "available_date": d,
                        "unit_nav": 4.18,
                        "accum_nav": 4.18,
                        "fund_shares": 1_000_000.0,
                        "share_available_date": d,
                    }
                    for d in days_20
                ]
            ),
            partition_key="2026",
        )
        snaps = query.snapshots(cutoff="2026-05-21T08:00:00Z")
        assert snaps
        assert snaps[0].startswith("lake:etf_bar_daily:gen-")

        lake_cands = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-21T08:00:00Z",
            source_snapshot_id=snaps[0],
            asset_exposure="A股宽基",
            sort_field="aum",
        )
        assert [c.ticker for c in lake_cands] == ["510300", "510500"]
        assert lake_cands[0].fields["aum"].value == pytest.approx(4_180_000.0)
        assert lake_cands[0].fields["daily_amount"].sample_count == 20
        assert (
            lake_cands[1].fields["daily_amount"].missing_reason
            == "incomplete_20_session_window"
        )
        assert (
            query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-21T08:00:00Z",
                source_snapshot_id=snaps[0],
                asset_exposure="跨境股票",
            )
            == []
        )

        # Without lake_market: snapshots delegates to metadata.instrument
        mock_meta = MagicMock(spec=MetadataService)
        mock_meta.instrument = MagicMock()
        mock_meta.instrument.list_etf_reference_snapshots.return_value = [
            {"snapshot_id": "meta-snap-1"}
        ]
        mock_meta.instrument.find_etf_reference.return_value = pl.DataFrame()
        no_lake_query = ETFCandidateQuery(mock_meta, lake_market=None)
        assert no_lake_query.snapshots(cutoff="2026-05-21T08:00:00Z") == ["meta-snap-1"]
        assert (
            no_lake_query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-21T08:00:00Z",
                source_snapshot_id="meta-snap-1",
            )
            == []
        )
        assert (
            no_lake_query._load_recent_etf_bars(
                date(2026, 5, 20), QueryClock.post_close(date(2026, 5, 20))
            )
            == {}
        )
    finally:
        pool.close_all()


@pytest.mark.unit
def test_etf_candidates_observation_liquidity_invalid_fields_and_tracking_errors(
    tmp_path: Path,
) -> None:
    query, fx, pool = _setup_etf_env(tmp_path, name="etf_obs_liq")
    try:
        days_20 = _trading_days_ending(date(2026, 5, 20), 20)
        days_253 = _trading_days_ending(date(2026, 5, 20), 253)

        rows: list[dict[str, object]] = [
            _obs(2_000_001, "tracking_index", "000300.SH", published_at="bad-ts"),
            _obs(2_000_001, "extra_ignored_field", "foo"),
            _obs(2_000_001, "management_fee", "not-a-number"),
            # Future snapshot excluded by cutoff in snapshots() and list_candidates()
            _obs(
                2_000_001,
                "tracking_index",
                "000300.SH",
                published_at="2026-09-01T08:00:00Z",
                snapshot_id="snapshot:recorded:future",
            ),
            # Expired observation skipped by half-open effective_to
            _obs(
                2_000_001,
                "custody_fee",
                "0.1",
                effective_from="2025-01-01",
                effective_to="2026-05-20",
            ),
            *(
                _obs(
                    2_000_001,
                    "daily_amount",
                    str(100_000 + idx * 1000),
                    unit="CNY",
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_20)
            ),
            *(
                _obs(
                    2_000_002,
                    "daily_amount",
                    "bad-num" if idx == 0 else "100000",
                    unit="CNY",
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_20)
            ),
            _obs(2_000_002, "tracking_index", "000905.SH", unit="index"),
            _obs(2_000_002, "asset_class", "A股宽基"),
            *(
                _obs(
                    2_000_002,
                    "benchmark_total_return",
                    str(100 + idx),
                    unit="CNY:index_total_return:000905.SH",
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
            ),
        ]
        _write_ref_parquet(fx, rows)

        snaps = query.snapshots(cutoff="2026-05-22T02:00:00Z")
        assert "snapshot:recorded:s3" in snaps
        assert "snapshot:recorded:future" not in snaps

        with pytest.raises(AppQueryError, match="future at cutoff"):
            query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-22T02:00:00Z",
                source_snapshot_id="snapshot:recorded:future",
            )

        cands = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id="snapshot:recorded:s3",
        )
        by_t = {c.ticker: c for c in cands}
        assert set(by_t) == {"510300", "510500"}
        assert (
            by_t["510300"].fields["management_fee"].missing_reason
            == "invalid_numeric_observation"
        )
        assert by_t["510300"].fields["daily_amount"].value == pytest.approx(109_500.0)
        assert by_t["510300"].tracking is not None
        assert by_t["510300"].tracking.reason == "tracking_index_unavailable"

        assert (
            by_t["510500"].fields["daily_amount"].missing_reason
            == "invalid_amount_observation"
        )
        assert by_t["510500"].tracking is not None
        assert by_t["510500"].tracking.reason == "fund_nav_total_return_missing"

        # Asset exposure filter skips 510300 cleanly
        filtered = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id="snapshot:recorded:s3",
            asset_exposure="A股宽基",
        )
        assert [c.ticker for c in filtered] == ["510500"]
    finally:
        pool.close_all()


@pytest.mark.unit
def test_etf_candidates_tracking_benchmark_missing_levels_and_formal_unready(
    tmp_path: Path,
) -> None:
    query, fx, pool = _setup_etf_env(tmp_path, name="etf_track_err")
    try:
        days_253 = _trading_days_ending(date(2026, 5, 20), 253)

        # Case 1: benchmark missing + mismatched currency + tracking_relation_changed
        rows_c1: list[dict[str, object]] = [
            _obs(2_000_001, "tracking_index", "000300.SH", unit="index"),
            _obs(
                2_000_001, "daily_amount", "50000", observed_on=days_253[-1].isoformat()
            ),
            *(
                _obs(
                    2_000_001,
                    "nav_total_return",
                    str(100 + idx),
                    unit="CNY:nav_total_return",
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
            ),
            _obs(2_000_002, "tracking_index", "000905.SH", unit="index"),
            *(
                _obs(
                    2_000_002,
                    field,
                    str(100 + idx),
                    unit=unit,
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
                for field, unit in (
                    ("nav_total_return", "CNY:nav_total_return"),
                    ("benchmark_total_return", "USD:index_total_return:000905.SH"),
                )
            ),
        ]
        _write_ref_parquet(fx, rows_c1)
        c1 = {
            c.ticker: c
            for c in query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-22T02:00:00Z",
                source_snapshot_id="snapshot:recorded:s3",
            )
        }
        assert (
            c1["510300"].fields["daily_amount"].missing_reason
            == "incomplete_20_session_window"
        )
        assert c1["510300"].tracking is not None
        assert c1["510300"].tracking.reason == "benchmark_total_return_missing"
        assert c1["510500"].tracking is not None
        assert c1["510500"].tracking.reason == "currency_or_benchmark_mismatch"

        # Case 2: non-positive level (0) + overflow level (raises ValueError)
        rows_c2: list[dict[str, object]] = [
            _obs(2_000_001, "tracking_index", "000300.SH", unit="index"),
            *(
                _obs(
                    2_000_001,
                    field,
                    "0"
                    if (idx == 0 and field == "nav_total_return")
                    else str(100 + idx),
                    unit=unit,
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
                for field, unit in (
                    ("nav_total_return", "CNY:nav_total_return"),
                    ("benchmark_total_return", "CNY:index_total_return:000300.SH"),
                )
            ),
            _obs(2_000_002, "tracking_index", "000905.SH", unit="index"),
            *(
                _obs(
                    2_000_002,
                    field,
                    "1e-300" if (idx == 0 and field == "nav_total_return") else "1e300",
                    unit=unit,
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
                for field, unit in (
                    ("nav_total_return", "CNY:nav_total_return"),
                    ("benchmark_total_return", "CNY:index_total_return:000905.SH"),
                )
            ),
        ]
        _write_ref_parquet(fx, rows_c2)
        c2 = {
            c.ticker: c
            for c in query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-22T02:00:00Z",
                source_snapshot_id="snapshot:recorded:s3",
            )
        }
        assert c2["510300"].tracking is not None
        assert c2["510300"].tracking.reason == "invalid_total_return_level"
        assert c2["510500"].tracking is not None
        assert c2["510500"].tracking.reason == "invalid_total_return_level"

        # Case 3: valid recorded tracking, tracking_relation_changed, formal_unready
        rows_c3: list[dict[str, object]] = [
            _obs(2_000_001, "tracking_index", "000300.SH", unit="index"),
            *(
                _obs(
                    2_000_001,
                    field,
                    str(100 * 1.01**idx),
                    unit=unit,
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                )
                for idx, d in enumerate(days_253)
                for field, unit in (
                    ("nav_total_return", "CNY:nav_total_return"),
                    ("benchmark_total_return", "CNY:index_total_return:000300.SH"),
                )
            ),
            _obs(
                2_000_002,
                "tracking_index",
                "000905.SH",
                unit="index",
                effective_from="2026-05-01",
            ),
            _obs(
                2_000_001,
                "tracking_index",
                "000300.SH",
                unit="index",
                source="official",
                snapshot_id="snapshot:formal:v1",
            ),
            *(
                _obs(
                    2_000_001,
                    field,
                    str(100 + idx),
                    unit=unit,
                    observed_on=d.isoformat(),
                    effective_from=d.isoformat(),
                    source="official",
                    snapshot_id="snapshot:formal:v1",
                )
                for idx, d in enumerate(days_253)
                for field, unit in (
                    ("nav_total_return", "CNY:nav_total_return"),
                    ("benchmark_total_return", "CNY:index_total_return:000300.SH"),
                )
            ),
        ]
        _write_ref_parquet(fx, rows_c3)
        c3_rec = {
            c.ticker: c
            for c in query.list_candidates(
                asof="2026-05-20",
                cutoff="2026-05-22T02:00:00Z",
                source_snapshot_id="snapshot:recorded:s3",
            )
        }
        assert c3_rec["510300"].tracking is not None
        assert c3_rec["510300"].tracking.status == "reference_only"
        assert c3_rec["510500"].tracking is not None
        assert c3_rec["510500"].tracking.reason == "tracking_relation_changed"

        c3_formal = query.list_candidates(
            asof="2026-05-20",
            cutoff="2026-05-22T02:00:00Z",
            source_snapshot_id="snapshot:formal:v1",
            exposure="000300.SH",
        )
        assert len(c3_formal) == 1
        assert c3_formal[0].tracking is not None
        assert c3_formal[0].tracking.reason == "formal_data_unready"
    finally:
        pool.close_all()
