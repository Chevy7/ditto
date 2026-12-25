"""Per-day fetch windows and weekly snapshots (local-207)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_corp_equity_pledge_weekly_dates,
    fetch_smart_share_float_range,
)
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_eq_margin_daily_dates,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow

_Handler = Callable[[str, dict[str, Any]], pl.DataFrame]


class _RecordingClient:
    """Tushare stub returning whatever ``handler`` says and recording every call."""

    def __init__(self, handler: _Handler) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        self.calls.append({"api": api_name, **params})
        return self._handler(api_name, params)

    def query_each[T](
        self, items: list[T], query_one: Callable[[Any, T], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]


def _as_client(stub: Any) -> TushareClient:
    return cast(TushareClient, stub)


def _store(
    tmp_path: Path, *, calendar: list[tuple[date, bool]] | None = None
) -> ReferenceStore:
    store = ReferenceStore(tmp_path / "state")
    if calendar is not None:
        store.upsert_trading_calendar("SSE", calendar)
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


def _december() -> list[tuple[date, bool]]:
    """Weekdays from 2026-11-30 open, except Friday 2026-12-11."""
    days: list[tuple[date, bool]] = []
    cur = date(2026, 11, 30)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5 and cur != date(2026, 12, 11)))
        cur += timedelta(days=1)
    return days


class TestShareFloat:
    def test_walks_one_natural_day_per_call(self, tmp_path: Path) -> None:
        # A whole-year range made the proxy echo an earlier page instead of
        # advancing, so no call may span more than a day.
        client = _RecordingClient(lambda _api, _params: pl.DataFrame())
        fetch_smart_share_float_range(
            client=_as_client(client),
            reference_store=_store(tmp_path),
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 17),
        )
        assert [(call["start_date"], call["end_date"]) for call in client.calls] == [
            (day, day)
            for day in (
                "20261210",
                "20261211",
                "20261212",
                "20261213",
                "20261214",
                "20261215",
                "20261216",
                "20261217",
            )
        ]

    def test_rows_from_every_day_are_kept(self, tmp_path: Path) -> None:
        def handler(_api: str, params: dict[str, Any]) -> pl.DataFrame:
            day = params["start_date"]
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000001.SZ"],
                    "ann_date": [day, day],
                    "float_date": [day, day],
                    "float_share": [1.0, 2.0],
                    "float_ratio": [0.01, 0.02],
                    "holder_name": ["甲", "乙"],
                    "share_type": ["A", "A"],
                }
            )

        client = _RecordingClient(handler)
        out = fetch_smart_share_float_range(
            client=_as_client(client),
            reference_store=_store(tmp_path),
            start_date=date(2026, 12, 15),
            end_date=date(2026, 12, 16),
        )
        assert out.height == 4
        assert sorted(out["unlock_date"].to_list()) == [
            date(2026, 12, 15),
            date(2026, 12, 15),
            date(2026, 12, 16),
            date(2026, 12, 16),
        ]


class TestPledgeMargin:
    def test_pledge_stat_is_asked_only_on_weekly_snapshot_days(
        self, tmp_path: Path
    ) -> None:
        store = _store(tmp_path, calendar=_december())
        asked: list[str] = []

        def handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
            if api == "pledge_stat":
                asked.append(params["end_date"])
                return pl.DataFrame()
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [params["trade_date"]],
                    "rzye": [1.0],
                }
            )

        client = _RecordingClient(handler)
        open_days = [
            day
            for day, is_open in _december()
            if is_open and date(2026, 12, 7) <= day <= date(2026, 12, 18)
        ]
        out_pledge = fetch_corp_equity_pledge_weekly_dates(
            client=_as_client(client), reference_store=store, trade_dates=open_days
        )
        out_margin = fetch_eq_margin_daily_dates(
            client=_as_client(client), reference_store=store, trade_dates=open_days
        )
        # Friday 12-11 is closed, so Thursday 12-10 closes that week.
        assert asked == ["20261210", "20261218"]
        assert out_pledge.is_empty()
        assert out_margin.height == len(open_days)

    def test_pledge_stat_without_a_calendar_is_asked_every_day(
        self, tmp_path: Path
    ) -> None:
        client = _RecordingClient(lambda _api, _params: pl.DataFrame())
        fetch_corp_equity_pledge_weekly_dates(
            client=_as_client(client),
            reference_store=_store(tmp_path),
            trade_dates=[date(2026, 12, 15), date(2026, 12, 16)],
        )
        assert [
            call["end_date"] for call in client.calls if call["api"] == "pledge_stat"
        ] == [
            "20261215",
            "20261216",
        ]


class _NullClient:
    """Stand-in for the TushareClient context the wave wrappers open."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        _ = args, kwargs

    def __enter__(self) -> _NullClient:
        return self

    def __exit__(self, *exc: object) -> None:
        _ = exc


def test_wave4_margin_is_fetched_for_the_previous_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ditto_data.ingestion.descriptors import equities

    seen: list[tuple[date, ...]] = []
    monkeypatch.setattr(lake_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        equities,
        "fetch_eq_margin_daily_dates",
        lambda **kwargs: (
            seen.append(kwargs["trade_dates"]) or empty_lake_frame("eq_margin_daily")
        ),
    )
    handlers = lake_runtime.build_lake_wave_handlers(
        reference_store=_store(tmp_path / "cal", calendar=_december()),
        catalog_store=LakeCatalogStore(tmp_path / "cal" / "state"),
        cn_bond_provider=cast(Any, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    handlers["eq_margin_daily"](date(2026, 12, 14))
    # margin_detail publishes the previous session at 08:30, sometimes after
    # 08:45: Monday 12-14 re-reads the last three sessions, so a session that
    # answered empty on one wave is asked again. Friday 12-11 is closed.
    assert seen == [(date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10))]

    # Without a calendar nothing can say which session was the previous one.
    handlers = lake_runtime.build_lake_wave_handlers(
        reference_store=_store(tmp_path / "nocal"),
        catalog_store=LakeCatalogStore(tmp_path / "nocal" / "state"),
        cn_bond_provider=cast(Any, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    with pytest.raises(LookupError):
        handlers["eq_margin_daily"](date(2026, 12, 14))
    assert seen == [(date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10))]
