"""Unit tests for configurable fetch_lanes and sparse daily range batching."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import polars as pl
import pytest
import respx
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import NetworkError, SourceFetchError
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _collect_sparse_daily_range,
    _query_range_with_bisection,
)
from ditto_data.ingestion.fetchers.equities_pit import _fetch_stock_st_keys
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_smart_industry_flow_dates,
    fetch_smart_limit_list_dates,
)
from ditto_data.ingestion.fetchers.etfs import fetch_etf_bar_daily_dates
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.gateway_response import (
    validate_tushare_response,
)
from ditto_data.sources.tushare.transport.pagination import resolve_page_size
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger


class _RecordingClient:
    """Minimal TushareClient-like stub that records query_each & query calls."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.query_each_calls: int = 0

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        self.calls.append((api_name, dict(params)))
        return self._handler(api_name, fields, params)

    def query_each(self, items: list[Any], query_one: Any) -> list[pl.DataFrame]:
        self.query_each_calls += 1
        return [query_one(self, item) for item in items]


class _FakeReferenceStore:
    def __init__(self, instruments: list[dict[str, Any]]) -> None:
        defaults: dict[str, Any] = {
            "name": "Test",
            "exchange": "SSE",
            "board": "main",
            "list_date": date(2005, 1, 1),
            "delist_date": None,
            "etf_category": "broad_a",
            "settlement_cycle": 1,
            "price_limit_rate": 0.1,
            "nav_lag_days": 0,
        }
        self._instruments = [
            SimpleNamespace(
                **{
                    **defaults,
                    "vendor_code": item.get("vendor_code")
                    or item.get("ts_code")
                    or item.get("ticker", ""),
                    **item,
                }
            )
            for item in instruments
        ]

    def list_instruments(self, *, asset_class: str | None = None) -> list[Any]:
        if asset_class is None:
            return list(self._instruments)
        return [i for i in self._instruments if i.asset_class == asset_class]

    def list_code_aliases(self, *, source: str | None = None) -> list[dict[str, Any]]:
        return []

    def list_alias_map(self, *, source: str | None = None) -> dict[str, str]:
        return {}

    def prev_trading_day(self, target: date) -> date:
        cur = target - timedelta(days=1)
        while cur.weekday() >= 5:
            cur -= timedelta(days=1)
        return cur

    def list_trading_days(self, start: date, end: date) -> list[date]:
        days: list[date] = []
        cur = start
        while cur <= end:
            if cur.weekday() < 5:
                days.append(cur)
            cur += timedelta(days=1)
        return days


def test_pagination_registers_sparse_daily_caps() -> None:
    assert resolve_page_size("limit_list_d") == 2500
    assert resolve_page_size("moneyflow_ind_ths") == 5000


def test_tushare_client_query_each_respects_configured_fetch_lanes() -> None:
    settings = DataSourceSettings(
        http_base_url="http://127.0.0.1:9999",
        tushare_token="tok",
        fetch_lanes=5,
    )
    items = list(range(10))
    barrier = threading.Barrier(5, timeout=5.0)
    peak = 0
    inflight = 0
    lock = threading.Lock()
    worker_ids: set[int] = set()

    def _work(worker: TushareClient, idx: int) -> pl.DataFrame:
        nonlocal inflight, peak
        with lock:
            inflight += 1
            peak = max(peak, inflight)
            worker_ids.add(id(worker))
        if idx < 5:
            barrier.wait()
        with lock:
            inflight -= 1
        return pl.DataFrame({"i": [idx]})

    with TushareClient(settings=settings, token="tok") as client:
        out = client.query_each(items, _work)

    assert len(out) == 10
    assert peak == 5
    assert len(worker_ids) == 5


def test_query_range_with_bisection_fans_out_windows_via_query_each() -> None:
    def _handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        return pl.DataFrame({"trade_date": [params["start_date"]], "v": [1]})

    client = _RecordingClient(_handler)
    df = _query_range_with_bisection(
        cast(TushareClient, client),
        "limit_list_d",
        "trade_date,v",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 31),
        max_window_days=14,
    )
    assert client.query_each_calls == 1
    assert len(client.calls) == 3
    assert df.height == 3


def test_collect_sparse_daily_range_thresholds_filter_and_permission_degrade() -> None:
    short_days = [date(2024, 10, 8), date(2024, 10, 9), date(2024, 10, 10)]

    def _short_handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        assert "trade_date" in params
        return pl.DataFrame(
            {"trade_date": [params["trade_date"]], "ts_code": ["000001.SZ"]}
        )

    short_client = _RecordingClient(_short_handler)
    short_df = _collect_sparse_daily_range(
        cast(TushareClient, short_client),
        "limit_list_d",
        "ts_code,trade_date",
        short_days,
        max_window_days=14,
    )
    assert short_df.height == 3
    assert len(short_client.calls) == 3

    long_days = [date(2024, 10, d) for d in (8, 9, 10, 11, 14, 15, 16)]

    def _long_handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        assert "start_date" in params
        assert "end_date" in params
        return pl.DataFrame(
            {
                "trade_date": ["20241008", "20241012", "20241016"],
                "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ"],
            }
        )

    long_client = _RecordingClient(_long_handler)
    long_df = _collect_sparse_daily_range(
        cast(TushareClient, long_client),
        "limit_list_d",
        "ts_code,trade_date",
        long_days,
        max_window_days=14,
    )
    # 20241012 is not in long_days and must be filtered out.
    assert sorted(long_df["trade_date"].to_list()) == ["20241008", "20241016"]
    assert len(long_client.calls) == 1


@pytest.fixture
def denial_log() -> Iterator[list[dict[str, object]]]:
    events: list[dict[str, object]] = []
    sink = logger.add(
        lambda message: events.append(dict(message.record["extra"])),
        filter=lambda record: (
            record["extra"].get("event") == "ingestion_auxiliary_permission_denied"
        ),
    )
    try:
        yield events
    finally:
        logger.remove(sink)


def _collect_auxiliary(
    client: _RecordingClient, days: int, catalog: LakeCatalogStore | None
) -> pl.DataFrame:
    dates = [date(2024, 10, 8) + timedelta(days=i) for i in range(days)]
    flags, covered = _fetch_stock_st_keys(
        cast(TushareClient, client), dates, catalog_store=catalog
    )
    assert not covered
    return flags


def _denied_client(code: int = 403) -> _RecordingClient:
    def deny(_api: str, _fields: str, _params: dict[str, Any]) -> pl.DataFrame:
        validate_tushare_response(
            {
                "code": code,
                "msg": "没有接口访问权限 https://example.invalid/data?key=fixture-only-value",
            }
        )
        raise AssertionError("denial was not recognized")

    return _RecordingClient(deny)


@pytest.mark.parametrize("days", [1, 6])
@pytest.mark.parametrize("code", [403, 50101])
def test_permission_anomaly_keeps_actionable_reason_without_remote_query(
    tmp_path: Path,
    days: int,
    code: int,
    denial_log: list[dict[str, object]],
) -> None:
    client = _denied_client(code)
    assert _collect_auxiliary(client, days, LakeCatalogStore(tmp_path)).is_empty()
    assert len(client.calls) == 1
    (anomaly,) = LakeCatalogStore(tmp_path).list_dq_anomalies(
        dataset_key="eq_bar_daily"
    )
    assert anomaly.rule_code == "AUXILIARY_PERMISSION_DEGRADED"
    assert anomaly.trade_date == date(2024, 10, 7 + days)
    assert "permission denied" in anomaly.reason
    (event,) = denial_log
    assert "fixture-only-value" not in anomaly.reason + str(event)
    assert event["dataset_key"] == anomaly.dataset_key
    assert event["api_name"] == "stock_st"
    assert event["is_anomaly_recorded"] is True
    assert event["error"]
    assert str(event["error"]) in anomaly.reason
    if days == 1:
        assert event["trade_date"] == "2024-10-08"
    else:
        assert (event["start_date"], event["end_date"]) == ("2024-10-08", "2024-10-13")


@pytest.mark.parametrize("days", [1, 6])
@pytest.mark.parametrize("failure", ["proxy", "transport", "parameter", "unknown"])
def test_no_auxiliary_degradation_for_failed_transport_or_business_rejection(
    tmp_path: Path,
    days: int,
    failure: str,
    denial_log: list[dict[str, object]],
) -> None:
    def fail(_api: str, _fields: str, _params: dict[str, Any]) -> pl.DataFrame:
        if failure == "proxy":
            raise httpx.ProxyError("403 Forbidden")
        if failure == "transport":
            raise httpx.ReadError("HTTP 403 Forbidden")
        if failure == "parameter":
            validate_tushare_response({"code": 403, "msg": "参数错误 没有接口访问权限"})
        validate_tushare_response({"code": 40203, "msg": "没有接口访问权限"})
        raise AssertionError("gateway failure not recognized")

    client = _RecordingClient(fail)
    with pytest.raises(
        httpx.TransportError if failure in ("proxy", "transport") else SourceFetchError
    ):
        _collect_auxiliary(client, days, LakeCatalogStore(tmp_path))
    assert len(client.calls) == 1
    assert not denial_log
    assert not LakeCatalogStore(tmp_path).list_dq_anomalies()


def test_denial_with_no_catalog_or_write_failure_never_claims_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    denial_log: list[dict[str, object]],
) -> None:
    assert _collect_auxiliary(_denied_client(), 1, None).is_empty()
    assert denial_log[0]["is_anomaly_recorded"] is False
    catalog = LakeCatalogStore(tmp_path)

    def fail(_record: object) -> None:
        raise OSError("catalog unavailable")

    monkeypatch.setattr(catalog, "record_dq_anomaly", fail)
    with pytest.raises(OSError, match="catalog unavailable"):
        _collect_auxiliary(_denied_client(), 6, catalog)
    assert len(denial_log) == 1
    assert not catalog.list_dq_anomalies()


@pytest.mark.parametrize("days", [1, 6])
def test_forbidden_proxy_tunnel_is_not_an_endpoint_permission(
    days: int,
    tmp_path: Path,
    denial_log: list[dict[str, object]],
) -> None:
    settings = DataSourceSettings(
        http_base_url="https://example.invalid", tushare_token="fixture"
    )
    dates = [date(2024, 10, 8) + timedelta(days=i) for i in range(days)]
    with respx.mock() as http, TushareClient(settings=settings) as client:
        route = http.post("https://example.invalid/").mock(
            side_effect=httpx.ProxyError("403 Forbidden")
        )
        with pytest.raises(httpx.ProxyError):
            _fetch_stock_st_keys(
                client, dates, catalog_store=LakeCatalogStore(tmp_path)
            )
        assert route.call_count == 1
    assert not denial_log
    assert not LakeCatalogStore(tmp_path).list_dq_anomalies()


def test_sparse_daily_fetchers_use_range_windows_on_multi_day_backfill() -> None:
    ref = _FakeReferenceStore(
        [
            {
                "instrument_id": 1,
                "ts_code": "000001.SZ",
                "ticker": "000001.SZ",
                "asset_class": "stock",
            }
        ]
    )
    days = [date(2024, 10, d) for d in (8, 9, 10, 11, 14, 15, 16, 17)]

    def _limit_handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        assert "start_date" in params
        assert "end_date" in params
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ", "000001.SZ"],
                "trade_date": ["20241008", "20241012"],
                "limit": ["U", "U"],
                "close": [10.5, 11.0],
                "pct_chg": [10.0, 10.0],
            }
        )

    lim_client = _RecordingClient(_limit_handler)
    lim_df = fetch_smart_limit_list_dates(
        client=cast(TushareClient, lim_client),
        reference_store=cast(ReferenceReaderPort, ref),
        trade_dates=days,
    )
    assert lim_df.height == 1
    assert lim_df["trade_date"].to_list() == [date(2024, 10, 8)]
    assert len(lim_client.calls) == 1

    # stock_st 7-day range batching
    def _st_handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        assert "start_date" in params
        assert "end_date" in params
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": [params["start_date"]],
                "name": ["*ST测试"],
            }
        )

    st_client = _RecordingClient(_st_handler)
    st_keys, covered = _fetch_stock_st_keys(
        cast(TushareClient, st_client),
        days,
    )
    assert len(st_client.calls) == 2  # 10 days split into 7d + 3d windows
    assert not st_keys.is_empty()
    assert date(2024, 10, 8) in covered


def test_ths_industry_flow_range_batches_and_bisects_on_timeout() -> None:
    days = [date(2024, 10, d) for d in (8, 9, 10, 11, 14, 15, 16, 17)]
    seen: list[tuple[str, str]] = []

    def _ths_handler(_api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        pair = (params["start_date"], params["end_date"])
        seen.append(pair)
        if pair == ("20241008", "20241017"):
            raise NetworkError("timed out", source="tushare", timeout=True)
        return pl.DataFrame(
            {
                "trade_date": [params["start_date"]],
                "ts_code": ["881101.TI"],
                "industry": ["银行"],
                "lead_stock": ["平安银行"],
                "pct_change": [1.5],
                "company_num": [42],
                "net_buy_amount": [2.0],
                "net_sell_amount": [1.0],
                "net_amount": [1.0],
            }
        )

    client = _RecordingClient(_ths_handler)
    settings = DataSourceSettings(tushare_token="tok")
    df = fetch_smart_industry_flow_dates(
        settings=settings,
        client=cast(TushareClient, client),
        trade_dates=days,
    )
    assert ("20241008", "20241017") in seen
    assert len(seen) >= 3  # bisected into left + right halves
    assert df["net_amount"].to_list()[0] == pytest.approx(1e8)
    assert all(d in set(days) for d in df["trade_date"].to_list())


def test_etf_daily_uses_adaptive_range_windows_pre_2020() -> None:
    ref = _FakeReferenceStore(
        [
            {
                "instrument_id": 100,
                "ts_code": "510050.SH",
                "ticker": "510050.SH",
                "asset_class": "etf",
                "etf_category": "broad_a",
                "settlement_cycle": 1,
                "price_limit_rate": 0.1,
                "nav_lag_days": 0,
            }
        ]
    )
    days = [date(2015, 3, d) for d in (2, 3, 4, 5, 6, 9, 10)]

    def _etf_handler(api: str, _fields: str, params: dict[str, Any]) -> pl.DataFrame:
        if api == "fund_daily":
            assert "start_date" in params
            assert "end_date" in params
            return pl.DataFrame(
                {
                    "ts_code": ["510050.SH"] * len(days),
                    "trade_date": [d.strftime("%Y%m%d") for d in days],
                    "open": [2.5] * len(days),
                    "high": [2.6] * len(days),
                    "low": [2.4] * len(days),
                    "close": [2.55] * len(days),
                    "pre_close": [2.5] * len(days),
                    "vol": [1000.0] * len(days),
                    "amount": [2500.0] * len(days),
                }
            )
        if api == "fund_adj":
            assert "start_date" in params
            assert "end_date" in params
            return pl.DataFrame(
                {
                    "ts_code": ["510050.SH"] * len(days),
                    "trade_date": [d.strftime("%Y%m%d") for d in days],
                    "adj_factor": [1.2] * len(days),
                }
            )
        return pl.DataFrame()

    client = _RecordingClient(_etf_handler)
    df = fetch_etf_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=cast(ReferenceReaderPort, ref),
        trade_dates=days,
    )
    assert df.height == len(days)
    assert "unit_nav" not in df.columns
    assert "fund_shares" not in df.columns
    assert "ticker" not in df.columns
    fund_daily_calls = [c for c in client.calls if c[0] == "fund_daily"]
    fund_adj_calls = [c for c in client.calls if c[0] == "fund_adj"]
    assert len(fund_daily_calls) == 1
    assert len(fund_adj_calls) == 1


def test_sparse_range_edge_branches_empty_and_fail_closed() -> None:
    days = [date(2024, 10, d) for d in (8, 9, 10, 11, 14, 15, 16)]

    # Empty trade_dates returns empty frame immediately.
    empty_client = _RecordingClient(lambda *_a: pl.DataFrame())
    assert _collect_sparse_daily_range(
        cast(TushareClient, empty_client),
        "limit_list_d",
        "ts_code,trade_date",
        [],
        max_window_days=14,
    ).is_empty()
    assert empty_client.calls == []

    # Empty upstream frame returns empty frame.
    assert _collect_sparse_daily_range(
        cast(TushareClient, empty_client),
        "limit_list_d",
        "ts_code,trade_date",
        days,
        max_window_days=14,
    ).is_empty()

    # Non-permission error propagates fail-closed.
    def _boom_handler(*_a: Any) -> pl.DataFrame:
        raise ValueError("upstream boom")

    boom_client = _RecordingClient(_boom_handler)
    with pytest.raises(ValueError, match="upstream boom"):
        _collect_sparse_daily_range(
            cast(TushareClient, boom_client),
            "limit_list_d",
            "ts_code,trade_date",
            days,
            max_window_days=14,
        )

    # THS industry flow empty range returns empty schema frame, and non-bisectable
    # errors propagate fail-closed without bisecting.
    settings = DataSourceSettings(tushare_token="tok")
    ths_empty = fetch_smart_industry_flow_dates(
        settings=settings,
        client=cast(TushareClient, empty_client),
        trade_dates=days,
    )
    assert ths_empty.is_empty()

    with pytest.raises(SourceFetchError, match="upstream boom"):
        fetch_smart_industry_flow_dates(
            settings=settings,
            client=cast(TushareClient, boom_client),
            trade_dates=days,
        )
