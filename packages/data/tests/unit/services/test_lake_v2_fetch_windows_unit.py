"""Per-day fetch windows, weekly snapshots and the two-lane fan-out (local-207)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.config import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.services import _lake_v2_fetchers as fx
from ditto_data.services import lake_v2_runtime
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore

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


class _LanedClient(_RecordingClient):
    """Real-client shape: each lane borrows a sibling and the calls overlap."""

    def __init__(self, handler: _Handler) -> None:
        super().__init__(handler)
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append({"api": api_name, **params})
        time.sleep(0.02)
        with self._lock:
            self.active -= 1
        return self._handler(api_name, params)

    @contextmanager
    def sibling(self) -> Generator[_LanedClient]:
        yield self


def _as_client(stub: Any) -> TushareClient:
    return cast(TushareClient, stub)


def _store(
    tmp_path: Path, *, calendar: list[tuple[date, bool]] | None = None
) -> StateControlStore:
    store = StateControlStore(tmp_path / "state")
    if calendar is not None:
        store.upsert_trading_calendar("SSE", calendar)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="甲",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                ts_code="510300.SH",
                ticker="510300",
                name="丙ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                limit_pct=0.10,
                nav_lag_days=0,
                is_active=True,
            ),
        ]
    )
    return store


def _december() -> list[tuple[date, bool]]:
    """Weekdays from 2026-12-07 open, except Friday 2026-12-11."""
    days: list[tuple[date, bool]] = []
    cur = date(2026, 11, 30)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5 and cur != date(2026, 12, 11)))
        cur += timedelta(days=1)
    return days


class TestShareFloat:
    def test_walks_one_natural_day_per_call(self, tmp_path: Path) -> None:
        # Above 2000 rows the proxy echoes the first page, so no call may span
        # more than a day.
        client = _RecordingClient(lambda _api, _params: pl.DataFrame())
        fx.fetch_smart_share_float_range(
            client=_as_client(client),
            control_store=_store(tmp_path),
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
        out = fx.fetch_smart_share_float_range(
            client=_as_client(client),
            control_store=_store(tmp_path),
            start_date=date(2026, 12, 15),
            end_date=date(2026, 12, 16),
        )
        assert out.height == 4
        assert sorted(out["float_date"].to_list()) == [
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
        out = fx.fetch_smart_pledge_margin_dates(
            client=_as_client(client), control_store=store, trade_dates=open_days
        )
        # Friday 12-11 is closed, so Thursday 12-10 closes that week.
        assert asked == ["20261210", "20261218"]
        assert out.height == len(open_days)

    def test_pledge_stat_without_a_calendar_is_asked_every_day(
        self, tmp_path: Path
    ) -> None:
        client = _RecordingClient(lambda _api, _params: pl.DataFrame())
        fx.fetch_smart_pledge_margin_dates(
            client=_as_client(client),
            control_store=_store(tmp_path),
            trade_dates=[date(2026, 12, 15), date(2026, 12, 16)],
        )
        assert [
            call["end_date"] for call in client.calls if call["api"] == "pledge_stat"
        ] == [
            "20261215",
            "20261216",
        ]


class TestFanOut:
    def test_per_day_queries_run_on_two_lanes_in_order(self, tmp_path: Path) -> None:
        days = [date(2026, 12, 14) + timedelta(days=offset) for offset in range(6)]

        def handler(_api: str, params: dict[str, Any]) -> pl.DataFrame:
            return pl.DataFrame({"trade_date": [params["trade_date"]]})

        client = _LanedClient(handler)
        out = fx._collect_daily_parts(_as_client(client), "daily", "trade_date", days)
        assert client.peak == 2
        assert out["trade_date"].to_list() == [day.strftime("%Y%m%d") for day in days]

    def test_a_failed_day_fails_the_whole_fetch_when_closed(self) -> None:
        def handler(_api: str, params: dict[str, Any]) -> pl.DataFrame:
            if params["trade_date"] == "20261215":
                raise SourceFetchError("upstream dropped the request", source="tushare")
            return pl.DataFrame({"trade_date": [params["trade_date"]]})

        client = _LanedClient(handler)
        days = [date(2026, 12, 14) + timedelta(days=offset) for offset in range(3)]
        with pytest.raises(SourceFetchError, match="upstream dropped the request"):
            fx._collect_daily_parts(
                _as_client(client), "daily", "trade_date", days, fail_closed=True
            )
        # Tolerant callers keep the days that answered.
        out = fx._collect_daily_parts(_as_client(client), "daily", "trade_date", days)
        assert out.height == 2

    def test_a_client_without_siblings_stays_sequential(self) -> None:
        client = _RecordingClient(
            lambda _api, params: pl.DataFrame({"trade_date": [params["trade_date"]]})
        )
        out = fx._collect_daily_parts(
            _as_client(client),
            "daily",
            "trade_date",
            [date(2026, 12, 15), date(2026, 12, 16)],
        )
        assert out.height == 2

    def test_sibling_shares_the_token_and_closes_its_own_connection(self) -> None:
        with TushareClient(settings=DataSourceSettings(tushare_token="tok")) as client:
            with client.sibling() as other:
                assert other is not client
                assert other._token == client._token
                assert not other._client.is_closed
            assert other._client.is_closed
        assert client._client.is_closed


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
    seen: list[tuple[date, ...]] = []
    monkeypatch.setattr(lake_v2_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        lake_v2_runtime,
        "fetch_smart_pledge_margin_dates",
        lambda **kwargs: (
            seen.append(kwargs["trade_dates"])
            or empty_lake_frame("smart_pledge_margin")
        ),
    )
    handlers = lake_v2_runtime.build_lake_v2_wave_handlers(
        control_store=_store(tmp_path / "cal", calendar=_december()),
        cn_bond_provider=cast(Any, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    handlers["smart_pledge_margin"](date(2026, 12, 14))
    # margin_detail publishes the previous session at 08:30: Monday 12-14 asks
    # for Thursday 12-10, the last open day before the 12-11 holiday.
    assert seen == [(date(2026, 12, 10),)]

    seen.clear()
    handlers = lake_v2_runtime.build_lake_v2_wave_handlers(
        control_store=_store(tmp_path / "nocal"),
        cn_bond_provider=cast(Any, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    handlers["smart_pledge_margin"](date(2026, 12, 14))
    assert seen == [(date(2026, 12, 14),)]
