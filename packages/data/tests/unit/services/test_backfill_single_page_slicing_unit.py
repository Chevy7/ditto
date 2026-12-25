"""Regression tests for local-220 single-page slicing, bisection & namechange cache."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import (
    NetworkError,
    OffsetLimitExceededError,
    PaginationCorruptionError,
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.ingestion.fetchers.corporate_events import (
    ShareFloatFetchOptions,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
)
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.financials import fetch_equity_earnings_events_range
from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.pagination import (
    resolve_page_size,
    supports_offset_pagination,
)
from ditto_kernel.reference import InstrumentMasterRow


def _seed_reference_and_catalog(
    tmp_path: Path,
    *,
    stock_count: int = 2,
    bse_aliases: dict[str, str] | None = None,
) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    rows: list[InstrumentMasterRow] = []
    for idx in range(1, stock_count + 1):
        code = f"{idx:06d}.SZ"
        rows.append(
            InstrumentMasterRow(
                instrument_id=idx,
                vendor_code=code,
                ticker=f"{idx:06d}",
                name=f"Stock{idx}",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2005, 1, 4),
                is_active=True,
            )
        )
    if bse_aliases:
        next_id = stock_count + 1
        alias_entries: list[tuple[int, str]] = []
        for old_code, new_code in bse_aliases.items():
            rows.append(
                InstrumentMasterRow(
                    instrument_id=next_id,
                    vendor_code=new_code,
                    ticker=new_code.split(".")[0],
                    name=f"BSE{next_id}",
                    asset_class="stock",
                    exchange="BSE",
                    board="bse",
                    list_date=date(2020, 1, 2),
                    is_active=True,
                )
            )
            alias_entries.append((next_id, old_code))
            next_id += 1
        ref_store.upsert_instruments(rows)
        for inst_id, old_code in alias_entries:
            ref_store.upsert_alias(
                instrument_id=inst_id,
                source="tushare",
                alias_code=old_code,
                effective_from=date(2020, 1, 2),
            )
    else:
        ref_store.upsert_instruments(rows)
    return ref_store, cat_store


def _make_patched_client(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> TushareClient:
    client = TushareClient(settings=DataSourceSettings(tushare_token="tok"))
    monkeypatch.setattr(client, "query", handler)
    monkeypatch.setattr(
        client,
        "query_each",
        lambda items, fn: [fn(client, item) for item in items],
    )
    return client


def _window_span_days(params: dict[str, Any]) -> int:
    s = date.fromisoformat(
        f"{params['start_date'][:4]}-{params['start_date'][4:6]}-{params['start_date'][6:8]}"
    )
    e = date.fromisoformat(
        f"{params['end_date'][:4]}-{params['end_date'][4:6]}-{params['end_date'][6:8]}"
    )
    return (e - s).days + 1


def test_documented_page_sizes_cover_holder_and_repurchase_endpoints() -> None:
    assert resolve_page_size("stk_holdernumber") == 3000
    assert resolve_page_size("stk_holdertrade") == 3000
    assert resolve_page_size("repurchase") == 2000
    assert supports_offset_pagination("share_float") is False


def test_earnings_events_slices_windows_and_bisects_on_offset_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[tuple[str, dict[str, Any]]] = []
    injected_offset_once = {"done": False}
    injected_timeout_once = {"done": False}

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        calls.append((api_name, dict(params)))
        if api_name == "forecast_vip":
            span = _window_span_days(params)
            if not injected_offset_once["done"] and span > 100:
                injected_offset_once["done"] = True
                raise SourceFetchError(
                    message="参数校验失败, offset",
                    source="tushare",
                    details={"failure_code": "SOURCE_PARAMETER_ERROR"},
                )
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": [params["start_date"]],
                    "end_date": [params["start_date"]],
                    "type": ["预增"],
                    "update_flag": [0],
                }
            )
        if api_name == "express_vip":
            span = _window_span_days(params)
            if not injected_timeout_once["done"] and span > 200:
                injected_timeout_once["done"] = True
                raise SourceFetchError(
                    message="Tushare API 请求超时 (API: express_vip)",
                    source="tushare",
                    details={"failure_code": "SOURCE_TIMEOUT"},
                )
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": [params["start_date"]],
                    "end_date": [params["start_date"]],
                    "revenue": [100.0],
                    "n_income_attr_p": [20.0],
                    "is_audit": [0],
                }
            )
        if api_name == "fina_audit_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": [params["start_date"]],
                    "end_date": [params["start_date"]],
                    "audit_result": ["标准无保留意见"],
                }
            )
        return pl.DataFrame()

    client = _make_patched_client(monkeypatch, _handler)
    df = fetch_equity_earnings_events_range(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2023, 1, 1),
        end_date=date(2025, 12, 31),
    )

    fc_spans = [_window_span_days(p) for api, p in calls if api == "forecast_vip"]
    ex_spans = [_window_span_days(p) for api, p in calls if api == "express_vip"]
    au_spans = [_window_span_days(p) for api, p in calls if api == "fina_audit_vip"]
    assert fc_spans
    assert max(fc_spans) <= 180
    assert ex_spans
    assert max(ex_spans) <= 365
    assert au_spans
    assert max(au_spans) <= 365
    assert injected_offset_once["done"]
    assert injected_timeout_once["done"]
    assert {"forecast", "express", "audit"}.issubset(set(df["event_type"].to_list()))


def test_fina_audit_vip_degrades_only_on_permission_and_fails_closed_otherwise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)

    def _perm_denied(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (fields, params)
        if api_name == "fina_audit_vip":
            raise SourceFetchError(
                message="抱歉\uff0c您没有接口访问权限",
                source="tushare",
                details={"failure_code": "SOURCE_PERMISSION_DENIED"},
            )
        if api_name == "forecast_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250401"],
                    "end_date": ["20241231"],
                    "type": ["预增"],
                    "update_flag": [0],
                }
            )
        return pl.DataFrame()

    df = fetch_equity_earnings_events_range(
        client=_make_patched_client(monkeypatch, _perm_denied),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2025, 4, 1),
        end_date=date(2025, 4, 1),
    )
    assert set(df["event_type"].to_list()) == {"forecast"}

    def _hard_failure(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (fields, params)
        if api_name == "fina_audit_vip":
            raise SourceFetchError(
                message="参数校验失败, offset",
                source="tushare",
                details={"failure_code": "SOURCE_PARAMETER_ERROR"},
            )
        return pl.DataFrame()

    with pytest.raises(SourceFetchError, match="offset"):
        fetch_equity_earnings_events_range(
            client=_make_patched_client(monkeypatch, _hard_failure),
            reference_store=ref_store,
            catalog_store=cat_store,
            start_date=date(2025, 4, 1),
            end_date=date(2025, 4, 1),
        )


@pytest.mark.parametrize(
    "exc",
    [
        SourceAuthenticationError(message="bad token", source="tushare"),
        SourceRateLimitError(message="rate limited", source="tushare"),
    ],
)
def test_auth_and_rate_limit_errors_never_trigger_pointless_bisection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    call_count = {"n": 0}

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields, params)
        call_count["n"] += 1
        raise exc

    with pytest.raises(type(exc)):
        fetch_equity_earnings_events_range(
            client=_make_patched_client(monkeypatch, _handler),
            reference_store=ref_store,
            catalog_store=cat_store,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 6, 30),
        )
    assert call_count["n"] == 1


def test_holder_number_long_window_batches_15_codes_with_aliases_and_bisects_dense(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(
        tmp_path,
        stock_count=16,
        bse_aliases={"430047.BJ": "920047.BJ"},
    )
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        assert api_name == "stk_holdernumber"
        calls.append(dict(params))
        codes = str(params["ts_code"]).split(",")
        # Force recursive code-list bisection on the first 15-code batch.
        if len(codes) == 15:
            return pl.DataFrame(
                {
                    "ts_code": [codes[0]] * 2800,
                    "ann_date": ["20240410"] * 2800,
                    "end_date": ["20240331"] * 2800,
                    "holder_num": [10000.0] * 2800,
                }
            )
        return pl.DataFrame(
            {
                "ts_code": codes,
                "ann_date": ["20240410"] * len(codes),
                "end_date": ["20240331"] * len(codes),
                "holder_num": [float(10000 + i) for i in range(len(codes))],
            }
        )

    client = _make_patched_client(monkeypatch, _handler)
    df = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="tok"),
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 12, 20),
        kind="number",
        lookback_days=600,
    )

    # 16 SZ stocks + 1 canonical BSE (920047.BJ) + 1 alias = 18 target codes.
    assert all(call.get("limit") == 3000 for call in calls)
    all_requested_codes = {
        code for call in calls for code in str(call["ts_code"]).split(",")
    }
    assert "430047.BJ" in all_requested_codes
    assert "920047.BJ" in all_requested_codes
    # First batch of 15 split into 7 + 8; second batch had 3 codes.
    batch_sizes = [len(str(call["ts_code"]).split(",")) for call in calls]
    assert 15 in batch_sizes
    assert 7 in batch_sizes
    assert 8 in batch_sizes
    assert 3 in batch_sizes
    # Alias row resolved to canonical 920047.BJ -> 17 distinct instruments total.
    assert df["instrument_id"].n_unique() == 17


def test_holder_number_short_window_keeps_date_range_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path, stock_count=20)
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        calls.append(dict(params))
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260410"],
                "end_date": ["20260331"],
                "holder_num": [12345.0],
            }
        )

    df = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="tok"),
        client=_make_patched_client(monkeypatch, _handler),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 15),
        kind="number",
        lookback_days=14,
    )
    assert len(calls) == 1
    assert "ts_code" not in calls[0]
    assert df.height == 1


def test_holder_trade_slices_30d_windows_and_bisects_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[dict[str, Any]] = []
    timed_out_once = {"done": False}

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        assert api_name == "stk_holdertrade"
        calls.append(dict(params))
        if not timed_out_once["done"] and _window_span_days(params) >= 20:
            timed_out_once["done"] = True
            raise SourceFetchError(
                message="Tushare API 请求超时 (API: stk_holdertrade)",
                source="tushare",
                details={"failure_code": "SOURCE_TIMEOUT"},
            )
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [params["start_date"]],
                "holder_name": ["股东甲"],
                "holder_type": ["C"],
                "in_de": ["IN"],
                "change_vol": [1000.0],
                "close_date": [params["start_date"]],
                "cur_stage": ["完成"],
            }
        )

    df = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="tok"),
        client=_make_patched_client(monkeypatch, _handler),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2025, 4, 10),
        kind="trade",
        lookback_days=100,
    )
    assert timed_out_once["done"]
    assert all(_window_span_days(call) <= 30 for call in calls)
    assert df.height >= 4


def test_repurchase_slices_into_90d_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        assert api_name == "repurchase"
        calls.append(dict(params))
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [params["start_date"]],
                "end_date": [params["start_date"]],
                "exp_date": [params["end_date"]],
                "proc": ["实施"],
                "vol": [1000.0],
                "amount": [10000.0],
            }
        )

    df = fetch_smart_repurchase_range(
        client=_make_patched_client(monkeypatch, _handler),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
    )
    assert len(calls) == 5
    assert all(_window_span_days(call) <= 90 for call in calls)
    assert df.height == 5


def test_share_float_multi_day_uses_single_page_limit_6000_and_bootstrap_uses_30d(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        assert api_name == "share_float"
        calls.append(dict(params))
        span = _window_span_days(params)
        if span > 15:
            # Hit >= 5500 rows to force bisection from 30d -> 15d + 15d.
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 5600,
                    "ann_date": [params["start_date"]] * 5600,
                    "float_date": [params["start_date"]] * 5600,
                    "float_share": [1.0] * 5600,
                    "float_ratio": [0.01] * 5600,
                    "holder_name": ["甲"] * 5600,
                    "share_type": ["首发"] * 5600,
                }
            )
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [params["start_date"]],
                "float_date": [params["start_date"]],
                "float_share": [10.0],
                "float_ratio": [1.0],
                "holder_name": ["甲"],
                "share_type": ["首发"],
            }
        )

    client = _make_patched_client(monkeypatch, _handler)
    df = fetch_smart_share_float_range(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 30),
        options=ShareFloatFetchOptions(chunk_days=30),
    )
    multi_day_calls = [call for call in calls if _window_span_days(call) > 1]
    assert all(call.get("limit") == 6000 for call in multi_day_calls)
    assert len(calls) == 3  # 1 initial 30d + 2 bisected 15d halves
    assert df.height == 2

    # Single-day query must NOT cap limit at 6000 (keeps full pagination for mega days).
    single_calls: list[dict[str, Any]] = []

    def _rec_single(api_name: str = "", fields: str = "", **p: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        single_calls.append(dict(p))
        return pl.DataFrame()

    single_client = _make_patched_client(monkeypatch, _rec_single)
    fetch_smart_share_float_range(
        client=single_client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 1),
        options=ShareFloatFetchOptions(chunk_days=1),
    )
    assert len(single_calls) == 1
    assert "limit" not in single_calls[0]

    # Bootstrap hist path uses 30-day chunks instead of 1-day calls.
    boot_calls: list[dict[str, Any]] = []

    def _rec_boot(api_name: str = "", fields: str = "", **p: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        boot_calls.append(dict(p))
        return pl.DataFrame()

    from ditto_data.ingestion.descriptors.financials_events import (
        fetch_share_float_bootstrap,
    )

    boot_client = _make_patched_client(monkeypatch, _rec_boot)
    fetch_share_float_bootstrap(
        client=boot_client,
        reference_store=ref_store,
        catalog_store=cat_store,
        full_start=date(2024, 1, 1),
        full_end=date(2024, 3, 31),
    )
    hist_calls = [c for c in boot_calls if c["start_date"] <= "20240331"]
    assert len(hist_calls) == 4  # 91 days / 30d chunks = 4 (not 91!)
    assert all(c.get("limit") == 6000 for c in hist_calls if _window_span_days(c) > 1)


def test_namechange_cached_once_per_tushare_client_across_pre_2016_years(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path, stock_count=1)
    day_2014 = date(2014, 5, 5)
    day_2015 = date(2015, 5, 5)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (day_2014 - timedelta(days=1), False),
            (day_2014, True),
            (day_2015, True),
        ],
    )
    namechange_calls = {"n": 0}

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        td = str(params.get("trade_date", ""))
        if api_name == "daily":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [td],
                    "open": [10.0],
                    "high": [10.2],
                    "low": [9.9],
                    "close": [10.1],
                    "pre_close": [10.0],
                    "vol": [1000.0],
                    "amount": [10100.0],
                }
            )
        if api_name == "adj_factor":
            return pl.DataFrame(
                {"ts_code": ["000001.SZ"], "trade_date": [td], "adj_factor": [1.0]}
            )
        if api_name == "stk_limit":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [td],
                    "up_limit": [10.5],
                    "down_limit": [9.5],
                }
            )
        if api_name == "namechange":
            namechange_calls["n"] += 1
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "name": ["*ST甲"],
                    "start_date": ["20140101"],
                    "end_date": ["20151231"],
                }
            )
        return pl.DataFrame()

    client = _make_patched_client(monkeypatch, _handler)
    df1 = fetch_equity_daily_dates(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day_2014],
    )
    df2 = fetch_equity_daily_dates(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day_2015],
    )
    assert namechange_calls["n"] == 1
    assert df1["limit_rule"].to_list() == ["st_5pct"]
    assert df2["limit_rule"].to_list() == ["st_5pct"]


def test_holder_number_single_dense_code_falls_back_to_date_slicing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path, stock_count=1)
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        calls.append(dict(params))
        if params.get("limit") == 3000:
            # Even 1 stock exceeds 2800 rows over 2 years -> fallback to date windows.
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 2850,
                    "ann_date": ["20240410"] * 2850,
                    "end_date": ["20240331"] * 2850,
                    "holder_num": [10000.0] * 2850,
                }
            )
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [params["start_date"]],
                "end_date": [params["start_date"]],
                "holder_num": [15000.0],
            }
        )

    df = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="tok"),
        client=_make_patched_client(monkeypatch, _handler),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2025, 12, 31),
        kind="number",
        lookback_days=730,
    )
    fallback_calls = [c for c in calls if "limit" not in c]
    assert len(fallback_calls) >= 2
    assert all(_window_span_days(c) <= 365 for c in fallback_calls)
    assert df.height >= 2


def test_wrapped_pagination_corruption_and_network_timeout_bisect_in_holder_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #1: adapter wraps errors via __cause__; must still bisect."""
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    injected = {"corrupt": False, "timeout": False}

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        span = _window_span_days(params)
        if not injected["corrupt"] and span > 15:
            injected["corrupt"] = True
            raise PaginationCorruptionError(
                message="dup rows at offset=3000", source="tushare"
            )
        if not injected["timeout"] and span > 10:
            injected["timeout"] = True
            raise NetworkError(message="read timed out", source="tushare", timeout=True)
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [params["start_date"]],
                "holder_name": ["股东乙"],
                "holder_type": ["C"],
                "in_de": ["DE"],
                "change_vol": [500.0],
                "close_date": [params["start_date"]],
                "cur_stage": ["完成"],
            }
        )

    df = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="tok"),
        client=_make_patched_client(monkeypatch, _handler),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2025, 1, 30),
        kind="trade",
        lookback_days=29,
    )
    assert injected["corrupt"]
    assert injected["timeout"]
    assert df.height >= 2


def test_pagination_corruption_bisects_even_when_offset_echo_probe_is_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Findings #2 & #3: deep-page corruption bisects without re-running full window."""
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[tuple[str, str]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        if api_name != "forecast_vip":
            return pl.DataFrame()
        sd, ed = str(params["start_date"]), str(params["end_date"])
        calls.append((sd, ed))
        if sd == "20250401" and ed == "20250404":
            raise PaginationCorruptionError(
                message="deep page overlap", source="tushare"
            )
        # Emit an intentional boundary duplicate row across halves to verify dedup.
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ", "000001.SZ"],
                "ann_date": [sd, "20250402"],
                "end_date": ["20250331", "20250331"],
                "type": ["预增", "预增"],
                "update_flag": [0, 0],
            }
        )

    client = _make_patched_client(monkeypatch, _handler)
    monkeypatch.setattr(client, "probe_offset_echo", lambda *_a, **_k: False)
    df = fetch_equity_earnings_events_range(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2025, 4, 1),
        end_date=date(2025, 4, 4),
    )
    # Full window failed exactly once (not re-executed); bisected halves succeeded.
    assert calls.count(("20250401", "20250404")) == 1
    assert ("20250401", "20250402") in calls
    assert ("20250403", "20250404") in calls
    assert df.height == 3  # 20250401, 20250402 (deduped), 20250403


def test_single_day_leaf_failure_does_not_refetch_healthy_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #4: single-day timeout fails closed without sibling re-fetch."""
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path)
    calls: list[tuple[str, str]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        sd, ed = str(params["start_date"]), str(params["end_date"])
        calls.append((sd, ed))
        if sd == ed == "20250404":
            raise NetworkError(
                message="single-day timeout", source="tushare", timeout=True
            )
        # Force page_cap bisection until single days.
        if sd != ed:
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 3000,
                    "ann_date": [sd] * 3000,
                    "holder_name": ["股东甲"] * 3000,
                    "holder_type": ["C"] * 3000,
                    "in_de": ["IN"] * 3000,
                    "change_vol": [1.0] * 3000,
                    "close_date": [sd] * 3000,
                    "cur_stage": ["完成"] * 3000,
                }
            )
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": [sd],
                "holder_name": ["股东甲"],
                "holder_type": ["C"],
                "in_de": ["IN"],
                "change_vol": [1.0],
                "close_date": [sd],
                "cur_stage": ["完成"],
            }
        )

    with pytest.raises(SourceFetchError):
        fetch_smart_holder_window(
            settings=DataSourceSettings(tushare_token="tok"),
            client=_make_patched_client(monkeypatch, _handler),
            reference_store=ref_store,
            catalog_store=cat_store,
            target_date=date(2025, 4, 4),
            kind="trade",
            lookback_days=3,
        )
    assert calls.count(("20250404", "20250404")) == 1
    assert calls.count(("20250401", "20250402")) == 1


def test_share_float_single_day_offset_cap_falls_back_to_code_batches_with_bisection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mega unlock day exceeding offset cap falls back to ts_code batches & bisects."""
    ref_store, cat_store = _seed_reference_and_catalog(
        tmp_path,
        stock_count=4,
        bse_aliases={"830001.BJ": "920001.BJ"},
    )
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        assert api_name == "share_float"
        calls.append(dict(params))
        if "ts_code" not in params:
            raise OffsetLimitExceededError(
                message=(
                    "Tushare share_float pagination offset=110000 "
                    "exceeds gateway limit 100000"
                ),
                source="tushare",
                details={"failure_code": "SOURCE_OFFSET_LIMIT", "retryable": False},
            )
        batch_codes = str(params["ts_code"]).split(",")
        if len(batch_codes) > 2:
            raise OffsetLimitExceededError(
                message="dense batch exceeded offset cap",
                source="tushare",
                details={"failure_code": "SOURCE_OFFSET_LIMIT", "retryable": False},
            )
        rows = [
            {
                "ts_code": code,
                "ann_date": "20240207",
                "float_date": "20240219",
                "float_share": 10.0,
                "float_ratio": 1.0,
                "holder_name": f"Holder-{code}",
                "share_type": "首发战略配售股份",
            }
            for code in batch_codes
            if code in {"000001.SZ", "000004.SZ", "830001.BJ"}
        ]
        return pl.DataFrame(rows) if rows else pl.DataFrame()

    client = _make_patched_client(monkeypatch, _handler)
    df = fetch_smart_share_float_range(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2024, 2, 19),
        end_date=date(2024, 2, 19),
        options=ShareFloatFetchOptions(chunk_days=1),
    )
    assert any("ts_code" not in c for c in calls)
    code_calls = [c for c in calls if "ts_code" in c]
    assert code_calls
    assert all(c.get("float_date") == "20240219" for c in code_calls)
    # 000001.SZ (1), 000004.SZ (4), and 830001.BJ -> 920001.BJ (all 3 mapped) recovered.
    ts_by_id = ref_store.get_tickers_by_ids(df["instrument_id"].to_list())
    assert {ts_by_id[int(i)] for i in df["instrument_id"].to_list()} == {
        "000001.SZ",
        "000004.SZ",
        "920001.BJ",
    }
    assert df.height == 3


def test_share_float_by_ann_date_offset_cap_falls_back_to_code_batches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """by_ann_date=True falls back to ts_code batches on offset cap."""
    ref_store, cat_store = _seed_reference_and_catalog(tmp_path, stock_count=2)
    calls: list[dict[str, Any]] = []

    def _handler(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = (api_name, fields)
        calls.append(dict(params))
        if "ts_code" not in params:
            raise OffsetLimitExceededError(
                message="offset exceeded",
                source="tushare",
                details={"failure_code": "SOURCE_OFFSET_LIMIT", "retryable": False},
            )
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20240207"],
                "float_date": ["20240219"],
                "float_share": [5.0],
                "float_ratio": [0.5],
                "holder_name": ["机构甲"],
                "share_type": ["首发"],
            }
        )

    client = _make_patched_client(monkeypatch, _handler)
    df = fetch_smart_share_float_range(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2024, 2, 7),
        end_date=date(2024, 2, 7),
        options=ShareFloatFetchOptions(by_ann_date=True),
    )
    code_calls = [c for c in calls if "ts_code" in c]
    assert len(code_calls) == 1
    assert code_calls[0]["ann_date"] == "20240207"
    assert df.height == 1
    assert (
        ref_store.get_tickers_by_ids(df["instrument_id"].to_list())[
            int(df["instrument_id"][0])
        ]
        == "000001.SZ"
    )
