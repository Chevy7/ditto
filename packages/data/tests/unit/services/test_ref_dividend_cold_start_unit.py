"""Stock dividend cold start and the daily ex-date window (local-201 S1A, local-207)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.config import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.services import lake_v2_runtime
from ditto_data.services._lake_v2_fetchers import (
    fetch_ref_dividend_history,
    fetch_ref_dividend_range,
    ref_dividend_window_start,
)
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore

_PENDING = {
    "ts_code": ["000001.SZ"],
    "ann_date": ["20261217"],
    "ex_date": [None],
    "record_date": [None],
    "pay_date": [None],
    "div_proc": ["预案"],
}
_IMPLEMENTED = {
    "ts_code": ["000001.SZ"],
    "ann_date": ["20261217"],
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


def _store(tmp_path: Path) -> StateControlStore:
    store = StateControlStore(tmp_path / "state")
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
                instrument_id=2,
                ts_code="000002.SZ",
                ticker="000002",
                name="乙",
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


def _seed_calendar(store: StateControlStore) -> None:
    days: list[tuple[date, bool]] = []
    cur = date(2025, 12, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _seed_watermark(store: StateControlStore, *, latest: date) -> None:
    with sqlite3.connect(store.db_path) as con:
        con.execute(
            "INSERT OR REPLACE INTO dataset_watermarks (dataset_key, wave, "
            "latest_business_date, status, updated_at) "
            "VALUES ('ref_dividend', 'wave2', ?, 'ready', ?)",
            (latest.isoformat(), "2026-12-14T00:00:00+00:00"),
        )


def test_history_walks_ex_dates_and_keeps_only_dated_events(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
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
        control_store=store,
        start_date=date(2026, 12, 21),
        end_date=date(2026, 12, 31),
    )

    # Tushare ``dividend`` answers one ``ex_date`` per call: open days only, far
    # fewer calls than one per stock.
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
    assert out["ts_code"].to_list() == ["000001.SZ"]
    assert out["instrument_id"].to_list() == [1]
    assert out["ex_date"].to_list() == [date(2026, 12, 25)]
    assert out["cash_div_tax"].to_list() == [1.5]


def test_history_without_a_calendar_raises_before_any_call(tmp_path: Path) -> None:
    # An empty answer would read as a window without dividends.
    client = _RecordingClient(lambda _params: pl.DataFrame(_IMPLEMENTED))
    with pytest.raises(LookupError, match="no open day"):
        fetch_ref_dividend_history(
            client=cast(TushareClient, client),
            control_store=_store(tmp_path),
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

    store = _store(tmp_path)
    _seed_calendar(store)
    with pytest.raises(SourceFetchError, match="upstream dropped the request"):
        fetch_ref_dividend_history(
            client=cast(TushareClient, _RecordingClient(handler)),
            control_store=store,
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 31),
        )


def test_single_day_drops_announcements_without_ex_date(tmp_path: Path) -> None:
    client = _RecordingClient(lambda _params: pl.DataFrame(_PENDING))
    out = fetch_ref_dividend_range(
        client=cast(TushareClient, client),
        control_store=_store(tmp_path),
        target_date=date(2026, 12, 17),
    )
    # The lake key is (instrument_id, ann_date, ex_date): pending rows must not
    # reach the L1 gate.
    assert out.is_empty()


class TestDailyWindow:
    def test_reads_the_open_ex_dates_since_the_watermark(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        _seed_calendar(store)
        client = _RecordingClient(lambda _params: pl.DataFrame())
        fetch_ref_dividend_range(
            client=cast(TushareClient, client),
            control_store=store,
            target_date=date(2026, 12, 14),
            since=date(2026, 12, 12),
        )
        # Only the implementation row carries an ex-date and it keeps the
        # proposal's ann_date, so the ex-date is what is asked for. Saturday
        # and Sunday hold no ex-date, and no session ahead is read: an ex-date
        # that upstream moves later would stay behind as a phantom dividend.
        assert [call["ex_date"] for call in client.calls] == ["20261214"]
        assert "ts_code" not in client.calls[0]
        assert "imp_ann_date" not in client.calls[0]

    def test_a_dividend_announced_before_the_cold_start_handover_is_read_on_its_ex_date(
        self, tmp_path: Path
    ) -> None:
        """The cold start saw ex-dates up to Friday; the ex-date wave reads the rest."""
        store = _store(tmp_path)
        _seed_calendar(store)

        def handler(params: dict[str, Any]) -> pl.DataFrame:
            if params.get("ex_date") != "20261225":
                return pl.DataFrame()
            return pl.DataFrame(_IMPLEMENTED)

        out = fetch_ref_dividend_range(
            client=cast(TushareClient, _RecordingClient(handler)),
            control_store=store,
            target_date=date(2026, 12, 25),
            since=date(2026, 12, 23),
        )
        assert out["ex_date"].to_list() == [date(2026, 12, 25)]

    def test_fails_closed_when_the_calendar_ends_before_the_target(
        self, tmp_path: Path
    ) -> None:
        # A calendar that stops early cannot say which days since then were
        # open; the window must not be committed as a success.
        store = _store(tmp_path)
        _seed_calendar(store)  # covers 2025-12-01..2026-12-31
        client = _RecordingClient(lambda _params: pl.DataFrame())
        with pytest.raises(LookupError, match="Trading calendar ends"):
            fetch_ref_dividend_range(
                client=cast(TushareClient, client),
                control_store=store,
                target_date=date(2027, 1, 4),
            )
        assert client.calls == []

    def test_without_a_calendar_the_window_is_read_day_by_day(
        self, tmp_path: Path
    ) -> None:
        client = _RecordingClient(lambda _params: pl.DataFrame())
        fetch_ref_dividend_range(
            client=cast(TushareClient, client),
            control_store=_store(tmp_path),
            target_date=date(2026, 12, 14),
            since=date(2026, 12, 12),
        )
        # Nothing says which days are open, so every natural day is asked and
        # there is no forward look.
        assert [call["ex_date"] for call in client.calls] == [
            "20261212",
            "20261213",
            "20261214",
        ]

    def test_a_failed_day_raises_instead_of_committing_partial_coverage(
        self, tmp_path: Path
    ) -> None:
        def handler(params: dict[str, Any]) -> pl.DataFrame:
            if params.get("ex_date") == "20261214":
                raise SourceFetchError("upstream dropped the request", source="tushare")
            return pl.DataFrame(_IMPLEMENTED)

        store = _store(tmp_path)
        _seed_calendar(store)
        with pytest.raises(SourceFetchError, match="upstream dropped the request"):
            fetch_ref_dividend_range(
                client=cast(TushareClient, _RecordingClient(handler)),
                control_store=store,
                target_date=date(2026, 12, 14),
                since=date(2026, 12, 12),
            )


def test_window_starts_the_natural_day_after_the_last_success(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _seed_watermark(store, latest=date(2026, 12, 11))
    # Friday succeeded, Monday runs: Saturday and Sunday announcements count.
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 12, 12)


def test_window_rereads_the_previous_sessions_not_the_previous_natural_days(
    tmp_path: Path,
) -> None:
    """Friday's late announcements are still re-read on Monday and after holidays."""
    cur = date(2026, 11, 30)
    days: list[tuple[date, bool]] = []
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store = _store(tmp_path)
    store.upsert_trading_calendar("SSE", days)
    # Friday evening stored Friday's announcements: Monday still goes back to
    # the two sessions before it, Thursday and Friday, not just to Saturday.
    _seed_watermark(store, latest=date(2026, 12, 11))
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 12, 10)
    # A same-day rerun on Wednesday still starts on Monday.
    _seed_watermark(store, latest=date(2026, 12, 16))
    assert ref_dividend_window_start(store, date(2026, 12, 16)) == date(2026, 12, 14)

    holiday_store = _store(tmp_path / "holiday")
    holiday_store.upsert_trading_calendar(
        "SSE", [(day, is_open and day != date(2026, 12, 11)) for day, is_open in days]
    )
    # Friday 12-11 closed: the sessions before Monday are Wednesday and Thursday.
    _seed_watermark(holiday_store, latest=date(2026, 12, 10))
    assert ref_dividend_window_start(holiday_store, date(2026, 12, 14)) == date(
        2026, 12, 9
    )


def test_window_without_watermark_looks_back_one_week(tmp_path: Path) -> None:
    assert ref_dividend_window_start(_store(tmp_path), date(2026, 12, 14)) == date(
        2026, 12, 8
    )


def test_window_is_unbounded_for_reruns_and_stale_watermarks(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _seed_watermark(store, latest=date(2026, 12, 14))
    # A same-day rerun re-reads the last three natural days.
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 12, 12)
    # A workstation idle for months still recovers every missed announcement.
    _seed_watermark(store, latest=date(2026, 1, 5))
    assert ref_dividend_window_start(store, date(2026, 12, 14)) == date(2026, 1, 6)


def test_window_rereads_days_whose_announcements_arrive_after_the_fetch(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", control_store=store)
    # Monday evening stored one announcement dated Monday. The watermark is the
    # newest stored ann_date, so it moves to Monday even though announcements
    # published later that night are still missing; Tuesday must re-read Monday.
    writer.write_partition(
        "ref_dividend",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["000001.SZ"],
                "ann_date": [date(2026, 12, 14)],
                "ex_date": [date(2026, 12, 25)],
                "record_date": [date(2026, 12, 24)],
                "pay_date": [date(2026, 12, 26)],
                "cash_div_tax": [1.5],
                "stk_div": [0.0],
                "div_proc": ["实施"],
            }
        ),
        partition_key="all",
    )

    watermark = store.get_watermark("ref_dividend")
    assert watermark is not None
    assert watermark.latest_business_date == date(2026, 12, 14)
    assert ref_dividend_window_start(store, date(2026, 12, 15)) == date(2026, 12, 13)


def test_cold_start_dispatch_fetches_full_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    # The window ends today; pin the Shanghai wall clock the runtime reads.
    monkeypatch.setattr(lake_v2_runtime, "_today", lambda: date(2026, 12, 18))
    monkeypatch.setattr(lake_v2_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        lake_v2_runtime,
        "fetch_ref_dividend_history",
        lambda **kwargs: seen.append(kwargs) or empty_lake_frame("ref_dividend"),
    )
    fetchers = lake_v2_runtime.build_lake_v2_bootstrap_fetchers(
        control_store=_store(tmp_path),
        cn_bond_provider=cast(CnBondYieldProvider, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
        start_year=2026,
        end_year=2026,
    )
    fetchers.yearly_dataset_fetcher("ref_dividend", 2026)
    # The cold start walks the ex-dates of the bootstrap window.
    assert set(seen[0]) == {"client", "control_store", "start_date", "end_date"}
    assert seen[0]["start_date"] == date(2026, 1, 1)
    assert seen[0]["end_date"] == date(2026, 12, 18)


def test_daily_wave_passes_the_window_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _seed_watermark(store, latest=date(2026, 12, 11))
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(lake_v2_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        lake_v2_runtime,
        "fetch_ref_dividend_range",
        lambda **kwargs: seen.append(kwargs) or empty_lake_frame("ref_dividend"),
    )
    handlers = lake_v2_runtime.build_lake_v2_wave_handlers(
        control_store=store,
        cn_bond_provider=cast(CnBondYieldProvider, object()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    handlers["ref_dividend"](date(2026, 12, 14))
    assert seen[0]["target_date"] == date(2026, 12, 14)
    assert seen[0]["since"] == date(2026, 12, 12)
