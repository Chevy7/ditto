"""Stock dividend cold start and daily imp_ann_date window (local-208 D4(a), PR-2)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import IngestionRunInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_ref_dividend_history,
    fetch_ref_dividend_range,
    ref_dividend_window_start,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow

_PENDING = {
    "ts_code": ["000001.SZ"],
    "ann_date": ["20261217"],
    "imp_ann_date": [None],
    "ex_date": [None],
    "record_date": [None],
    "pay_date": [None],
    "div_proc": ["预案"],
}
_IMPLEMENTED = {
    "ts_code": ["000001.SZ"],
    "ann_date": ["20261110"],
    "imp_ann_date": ["20261217"],
    "ex_date": ["20261225"],
    "record_date": ["20261224"],
    "pay_date": ["20261226"],
    "cash_div_tax": [1.5],
    "stk_div": [0.0],
    "div_proc": ["实施"],
}


class _RecordingClient:
    """Tushare stub returning whatever ``handler`` says and recording every call."""

    def __init__(self, handler: Callable[[dict[str, Any]], pl.DataFrame]) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        self.calls.append({"api": api_name, **params})
        return self._handler(params)

    def query_each[T](
        self, items: list[T], query_one: Callable[[Any, T], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]


class _NullClient:
    """Stand-in for the TushareClient context the dispatch wrappers open."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _ = args, kwargs

    def __enter__(self) -> _NullClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        _ = exc


def _ref_store(tmp_path: Path) -> ReferenceStore:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="甲",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="000002.SZ",
                ticker="000002",
                name="乙",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="510300.SH",
                ticker="510300",
                name="丙ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
                is_active=True,
            ),
        ]
    )
    return store


def _catalog_store(tmp_path: Path) -> LakeCatalogStore:
    return LakeCatalogStore(tmp_path / "state")


def _seed_calendar(store: ReferenceStore) -> None:
    days: list[tuple[date, bool]] = []
    cur = date(2025, 12, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _seed_watermark(store: LakeCatalogStore, *, latest: date) -> None:
    with sqlite3.connect(store.db_path) as con:
        con.execute(
            "INSERT OR REPLACE INTO dataset_watermark (dataset_key, wave, "
            "latest_business_date, status, updated_at) "
            "VALUES ('corp_dividend_events', 'wave2', ?, 'ready', ?)",
            (latest.isoformat(), "2026-12-14T00:00:00+00:00"),
        )


def _seed_success_run(
    store: LakeCatalogStore, *, run_id: str, target_date: date
) -> None:
    store.record_ingestion_run(
        IngestionRunInput(
            run_id=run_id,
            wave="wave2",
            dataset_key="corp_dividend_events",
            source="tushare",
            target_date=target_date,
            status="success",
            rows_fetched=0,
            rows_written=0,
            duration_ms=10.0,
        )
    )


def test_history_walks_ex_dates_and_keeps_only_dated_events(
    tmp_path: Path,
) -> None:
    store = _ref_store(tmp_path)
    _seed_calendar(store)

    def handler(params: dict[str, Any]) -> pl.DataFrame:
        if params.get("ex_date") != "20261225":
            return pl.DataFrame()
        return pl.concat(
            [pl.DataFrame(_PENDING), pl.DataFrame(_IMPLEMENTED)],
            how="diagonal_relaxed",
        )

    client = _RecordingClient(handler)
    out = fetch_ref_dividend_history(
        client=cast(TushareClient, client),
        reference_store=store,
        start_date=date(2026, 12, 21),
        end_date=date(2026, 12, 31),
    )

    assert [call["ex_date"] for call in client.calls] == [
        "20261221",
        "20261222",
        "20261223",
        "20261224",
        "20261225",
        "20261228",
        "20261229",
        "20261230",
        "20261231",
    ]
    assert "ts_code" not in client.calls[0]
    assert out["instrument_id"].to_list() == [1]
    assert out["ex_date"].to_list() == [date(2026, 12, 25)]
    assert out["imp_ann_date"].to_list() == [date(2026, 12, 17)]
    assert out["cash_div_per_share_pretax"].to_list() == [1.5]


def test_history_without_a_calendar_raises_before_any_call(tmp_path: Path) -> None:
    client = _RecordingClient(lambda _params: pl.DataFrame(_IMPLEMENTED))
    with pytest.raises(LookupError, match="no open day"):
        fetch_ref_dividend_history(
            client=cast(TushareClient, client),
            reference_store=_ref_store(tmp_path),
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 31),
        )
    assert client.calls == []


def test_a_failed_day_raises_instead_of_storing_the_other_days(
    tmp_path: Path,
) -> None:
    def handler(params: dict[str, Any]) -> pl.DataFrame:
        if params.get("ex_date") == "20261223":
            raise SourceFetchError("upstream dropped the request", source="tushare")
        return pl.DataFrame(_IMPLEMENTED)

    store = _ref_store(tmp_path)
    _seed_calendar(store)
    with pytest.raises(SourceFetchError, match="upstream dropped the request"):
        fetch_ref_dividend_history(
            client=cast(TushareClient, _RecordingClient(handler)),
            reference_store=store,
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 31),
        )


def test_single_day_drops_announcements_without_ex_date(tmp_path: Path) -> None:
    client = _RecordingClient(lambda _params: pl.DataFrame(_PENDING))
    out = fetch_ref_dividend_range(
        client=cast(TushareClient, client),
        reference_store=_ref_store(tmp_path),
        target_date=date(2026, 12, 17),
    )
    assert out.is_empty()


class TestDailyImpAnnWindow:
    """PR-2 D4(a): daily Wave 2 queries by ``imp_ann_date`` across natural days."""

    def test_reads_every_natural_imp_ann_date_including_weekends(
        self, tmp_path: Path
    ) -> None:
        store = _ref_store(tmp_path)
        _seed_calendar(store)
        client = _RecordingClient(lambda _params: pl.DataFrame())
        fetch_ref_dividend_range(
            client=cast(TushareClient, client),
            reference_store=store,
            target_date=date(2026, 12, 14),
            since=date(2026, 12, 12),
        )
        # Implementation announcements can publish on Saturday/Sunday so D4(a)
        # walks natural calendar days on ``imp_ann_date`` (never ``ex_date``).
        assert [call["imp_ann_date"] for call in client.calls] == [
            "20261212",
            "20261213",
            "20261214",
        ]
        assert "ts_code" not in client.calls[0]
        assert "ex_date" not in client.calls[0]

    def test_captures_upcoming_ex_date_on_its_imp_ann_date_for_alerts_and_calendar(
        self, tmp_path: Path
    ) -> None:
        """D4(a) captures ex_date=12-25 immediately on imp_ann_date=12-17."""
        store = _ref_store(tmp_path)
        _seed_calendar(store)

        def handler(params: dict[str, Any]) -> pl.DataFrame:
            if params.get("imp_ann_date") != "20261217":
                return pl.DataFrame()
            return pl.DataFrame(_IMPLEMENTED)

        out = fetch_ref_dividend_range(
            client=cast(TushareClient, _RecordingClient(handler)),
            reference_store=store,
            target_date=date(2026, 12, 18),
            since=date(2026, 12, 16),
        )
        assert out["imp_ann_date"].to_list() == [date(2026, 12, 17)]
        assert out["ex_date"].to_list() == [date(2026, 12, 25)]

    def test_a_failed_day_raises_instead_of_committing_partial_coverage(
        self, tmp_path: Path
    ) -> None:
        def handler(params: dict[str, Any]) -> pl.DataFrame:
            if params.get("imp_ann_date") == "20261214":
                raise SourceFetchError("upstream dropped the request", source="tushare")
            return pl.DataFrame(_IMPLEMENTED)

        store = _ref_store(tmp_path)
        _seed_calendar(store)
        with pytest.raises(SourceFetchError, match="upstream dropped the request"):
            fetch_ref_dividend_range(
                client=cast(TushareClient, _RecordingClient(handler)),
                reference_store=store,
                target_date=date(2026, 12, 14),
                since=date(2026, 12, 12),
            )


def test_window_decoupled_from_stale_watermark_uses_30d_rolling_floor(
    tmp_path: Path,
) -> None:
    """PR-2 probe fix: off-season stale watermark does NOT trigger 100-day re-scan."""
    store = _catalog_store(tmp_path)
    # Last actual dividend was 4 months ago (watermark stuck on 2026-08-10),
    # while Wave 2 succeeded yesterday (2026-12-13) with 0 new dividends.
    _seed_watermark(store, latest=date(2026, 8, 10))
    _seed_success_run(store, run_id="run-prev", target_date=date(2026, 12, 13))

    # Window uses 30-day rolling floor (target - 29 days) instead of Aug 11!
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 11, 15)


def test_window_recovers_long_outage_from_last_successful_run(tmp_path: Path) -> None:
    """When offline > 30 days, cursor still catches up from last successful run."""
    store = _catalog_store(tmp_path)
    _seed_success_run(store, run_id="run-old", target_date=date(2026, 10, 1))
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 10, 2)


def test_window_without_prior_run_uses_30_day_rolling_window(tmp_path: Path) -> None:
    assert ref_dividend_window_start(_catalog_store(tmp_path), date(2026, 12, 14)) == (
        date(2026, 11, 15)
    )


def test_window_after_partition_write_tracks_imp_ann_date_watermark(
    tmp_path: Path,
) -> None:
    catalog_store = _catalog_store(tmp_path)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "event_key": ["1:2026-12-25"],
                "ann_date": [date(2026, 11, 10)],
                "imp_ann_date": [date(2026, 12, 14)],
                "available_date": [date(2026, 12, 15)],
                "ex_date": [date(2026, 12, 25)],
                "record_date": [date(2026, 12, 24)],
                "pay_date": [date(2026, 12, 26)],
                "cash_div_per_share_pretax": [1.5],
                "stock_div_per_share": [0.0],
                "stage": ["实施"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
            }
        ),
        partition_key="all",
    )
    watermark = catalog_store.get_watermark("corp_dividend_events")
    assert watermark is not None
    # D3: watermark date_column is imp_ann_date, not proposal ann_date.
    assert watermark.latest_business_date == date(2026, 12, 14)


def test_cold_start_dispatch_fetches_full_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    from ditto_data.ingestion.descriptors import financials_events

    monkeypatch.setattr(lake_runtime, "_today", lambda: date(2026, 12, 18))
    monkeypatch.setattr(lake_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        financials_events,
        "fetch_ref_dividend_history",
        lambda **kwargs: (
            seen.append(kwargs) or empty_lake_frame("corp_dividend_events")
        ),
    )
    fetchers = lake_runtime.build_lake_bootstrap_fetchers(
        reference_store=_ref_store(tmp_path),
        catalog_store=_catalog_store(tmp_path),
        cn_bond_provider=cast(CnBondYieldProvider, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
        year_range=(2026, 2026),
    )
    fetchers.yearly_dataset_fetcher("corp_dividend_events", 2026)
    assert set(seen[0]) == {
        "client",
        "reference_store",
        "catalog_store",
        "start_date",
        "end_date",
    }
    assert seen[0]["start_date"] == date(2026, 1, 1)
    assert seen[0]["end_date"] == date(2026, 12, 18)


def test_daily_wave_passes_window_start_and_sets_replace_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref_store = _ref_store(tmp_path)
    catalog_store = _catalog_store(tmp_path)
    _seed_success_run(catalog_store, run_id="run-prev", target_date=date(2026, 12, 11))
    seen: list[dict[str, Any]] = []
    from ditto_data.ingestion.descriptors import financials_events

    monkeypatch.setattr(lake_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        financials_events,
        "fetch_ref_dividend_range",
        lambda **kwargs: (
            seen.append(kwargs) or empty_lake_frame("corp_dividend_events")
        ),
    )
    handlers = lake_runtime.build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=catalog_store,
        cn_bond_provider=cast(CnBondYieldProvider, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    batch = handlers["corp_dividend_events"](date(2026, 12, 14))
    assert seen[0]["target_date"] == date(2026, 12, 14)
    assert seen[0]["since"] == date(2026, 11, 15)
    assert batch.replace_window == (
        "imp_ann_date",
        date(2026, 11, 15),
        date(2026, 12, 14),
    )
