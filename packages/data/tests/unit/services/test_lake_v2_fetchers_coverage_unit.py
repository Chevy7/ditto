"""Coverage unit tests for Data Layer v2 Tushare fetchers (_lake_v2_fetchers)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import polars as pl
import pytest
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _opt_float,
    _opt_str,
)
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_corp_equity_pledge_weekly_dates,
    fetch_ref_dividend_range,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
)
from ditto_data.ingestion.fetchers.equities import (
    fetch_equity_daily_basic_dates,
    fetch_equity_daily_dates,
    fetch_equity_moneyflow_dates,
)
from ditto_data.ingestion.fetchers.equities_pit import _attach_pit_names
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_eq_margin_daily_dates,
    fetch_smart_limit_list_dates,
)
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_nav_daily_dates,
)
from ditto_data.ingestion.fetchers.financials import (
    _normalize_fina_indicator_parts,
    fetch_equity_earnings_events_range,
    fetch_equity_fina_indicator_year,
    fetch_equity_financial_raw_year,
    fetch_equity_financial_ttm_from_raw,
)
from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
from ditto_data.ingestion.fetchers.indices_futures import (
    fetch_index_daily_range,
    fetch_index_futures_basis_range,
    fetch_index_valuation_range,
    fetch_ref_industry_member,
    fetch_sw_daily_and_valuation_range,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


class _DispatchTushareClient:
    """Lightweight TushareClient stub dispatching per api_name/params."""

    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], pl.DataFrame],
    ) -> None:
        self._handler = handler

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        return self._handler(api_name, params)

    def query_each(
        self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]


def _as_client(stub: _DispatchTushareClient) -> TushareClient:
    return cast(TushareClient, stub)


def _seed_store(tmp_path: Path, *, with_instruments: bool = True) -> ReferenceStore:
    store = ReferenceStore(tmp_path / "state")
    days: list[tuple[date, bool]] = []
    cur = date(2025, 1, 1)
    while cur <= date(2025, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    if with_instruments:
        store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1_000_001,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    board="main",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=2_000_001,
                    vendor_code="510300.SH",
                    ticker="510300",
                    name="沪深300ETF",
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


class TestHelperEdgeCases:
    """Fetch failures, optional fields and PIT names."""

    @pytest.mark.parametrize(
        "error", [RuntimeError("tushare 502"), httpx.StreamClosed()]
    )
    def test_sw_daily_distinguishes_transport_failure_from_empty_result(
        self, error: RuntimeError
    ) -> None:
        def _raising(_api: str, _params: dict[str, Any]) -> pl.DataFrame:
            raise error

        day = date(2026, 6, 5)
        with pytest.raises(type(error)) as caught:
            fetch_sw_daily_and_valuation_range(
                client=_as_client(_DispatchTushareClient(_raising)),
                start_date=day,
                end_date=day,
            )
        assert caught.value is error
        bars, valuation = fetch_sw_daily_and_valuation_range(
            client=_as_client(
                _DispatchTushareClient(lambda _api, _params: pl.DataFrame())
            ),
            start_date=day,
            end_date=day,
        )
        assert bars.is_empty()
        assert valuation.is_empty()

    def test_opt_float_opt_str_and_unparseable_namechange(self) -> None:
        df = pl.DataFrame({"a": [1]})
        out = df.select(
            _opt_float(df, "missing_num").alias("n"),
            _opt_str(df, "missing_str", "fallback").alias("s"),
        )
        assert out["n"][0] is None
        assert out["s"][0] == "fallback"

        # namechange with required cols but invalid start_date -> fallback
        joined = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": [date(2025, 5, 6)],
                "name": ["平安银行"],
            }
        )
        bad_nc = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "name": ["*ST平安"],
                "start_date": ["not-a-date"],
                "end_date": [None],
            }
        )
        attached = _attach_pit_names(joined, bad_nc)
        assert attached["_pit_name"][0] == "平安银行"


class TestDailyAndEtfFetchers:
    """Tests for equity_daily, daily_basic, moneyflow, and etf_daily fetchers."""

    def test_equity_daily_empty_and_unmatched_early_exits(self, tmp_path: Path) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        populated_store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 5, 6)

        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))
        assert fetch_equity_daily_dates(
            client=empty_client, reference_store=populated_store, trade_dates=()
        ).is_empty()
        assert fetch_equity_daily_dates(
            client=empty_client, reference_store=empty_store, trade_dates=(d1,)
        ).is_empty()
        assert fetch_equity_daily_dates(
            client=empty_client, reference_store=populated_store, trade_dates=(d1,)
        ).is_empty()

        # Unknown ts_code fails inner join -> empty_lake_frame
        unknown_client = _as_client(
            _DispatchTushareClient(
                lambda api, _p: (
                    pl.DataFrame(
                        {
                            "ts_code": ["999999.SZ"],
                            "trade_date": ["20250506"],
                            "open": [10.0],
                            "high": [10.5],
                            "low": [9.5],
                            "close": [10.2],
                            "pre_close": [10.0],
                            "vol": [1000.0],
                            "amount": [10000.0],
                        }
                    )
                    if api == "daily"
                    else pl.DataFrame()
                )
            )
        )
        assert fetch_equity_daily_dates(
            client=unknown_client, reference_store=populated_store, trade_dates=(d1,)
        ).is_empty()

    def test_equity_daily_basic_and_moneyflow_all_branches(
        self, tmp_path: Path
    ) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 5, 6)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        # Empty trade_dates, empty store, empty API response
        for fn in (fetch_equity_daily_basic_dates, fetch_equity_moneyflow_dates):
            assert fn(
                client=empty_client, reference_store=store, trade_dates=()
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=empty_store, trade_dates=(d1,)
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=store, trade_dates=(d1,)
            ).is_empty()

        # Unknown ts_code -> joined empty
        unknown_basic = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {"ts_code": ["999999.SZ"], "trade_date": ["20250506"], "pe": [10.0]}
                )
            )
        )
        assert fetch_equity_daily_basic_dates(
            client=unknown_basic, reference_store=store, trade_dates=(d1,)
        ).is_empty()
        assert fetch_equity_moneyflow_dates(
            client=unknown_basic, reference_store=store, trade_dates=(d1,)
        ).is_empty()

        # Valid daily_basic (also omits ps_ttm to hit missing optional column branch)
        valid_basic_client = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "pe": [8.5],
                        "pe_ttm": [8.0],
                        "pb": [0.7],
                        "ps": [1.5],
                        "dv_ratio": [4.0],
                        "dv_ttm": [4.2],
                        "total_mv": [200_000.0],
                        "circ_mv": [180_000.0],
                        "free_share": [50_000.0],
                        "turnover_rate_f": [1.2],
                        "volume_ratio": [1.1],
                    }
                )
            )
        )
        basic_out = fetch_equity_daily_basic_dates(
            client=valid_basic_client, reference_store=store, trade_dates=(d1,)
        )
        assert basic_out.height == 1
        assert basic_out["dividend_yield"][0] == pytest.approx(0.04)
        assert basic_out["total_market_cap"][0] == pytest.approx(2_000_000_000.0)
        assert basic_out["ps_ttm"][0] is None

        # Valid moneyflow (万元 -> RMB yuan)
        valid_mf_client = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "buy_sm_amount": [10.0],
                        "sell_sm_amount": [8.0],
                        "buy_md_amount": [20.0],
                        "sell_md_amount": [15.0],
                        "buy_lg_amount": [30.0],
                        "sell_lg_amount": [25.0],
                        "buy_elg_amount": [40.0],
                        "sell_elg_amount": [35.0],
                        "net_mf_amount": [17.0],
                    }
                )
            )
        )
        mf_out = fetch_equity_moneyflow_dates(
            client=valid_mf_client, reference_store=store, trade_dates=(d1,)
        )
        assert mf_out.height == 1
        assert mf_out["net_amount"][0] == pytest.approx(170_000.0)

    def test_etf_daily_early_exits_and_unknown_ticker(self, tmp_path: Path) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 5, 6)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        for fn in (fetch_etf_bar_daily_dates, fetch_etf_nav_daily_dates):
            assert fn(
                client=empty_client, reference_store=store, trade_dates=()
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=empty_store, trade_dates=(d1,)
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=store, trade_dates=(d1,)
            ).is_empty()

        unknown_etf_client = _as_client(
            _DispatchTushareClient(
                lambda api, _p: (
                    pl.DataFrame(
                        {
                            "ts_code": ["599999.SH"],
                            "trade_date": ["20250506"],
                            "open": [1.0],
                            "high": [1.1],
                            "low": [0.9],
                            "close": [1.05],
                            "pre_close": [1.0],
                            "vol": [100.0],
                            "amount": [100.0],
                        }
                    )
                    if api == "fund_daily"
                    else (
                        pl.DataFrame(
                            {
                                "ts_code": ["599999.SH"],
                                "nav_date": ["20250506"],
                                "ann_date": ["20250506"],
                                "unit_nav": [1.05],
                            }
                        )
                        if api == "fund_nav"
                        else pl.DataFrame()
                    )
                )
            )
        )
        assert fetch_etf_bar_daily_dates(
            client=unknown_etf_client, reference_store=store, trade_dates=(d1,)
        ).is_empty()
        assert fetch_etf_nav_daily_dates(
            client=unknown_etf_client, reference_store=store, trade_dates=(d1,)
        ).is_empty()


class TestIndexAndFuturesBasisFetchers:
    """Tests for index_daily, index_valuation, and index_futures_basis fetchers."""

    def test_index_daily_and_valuation_empty_and_partial_hits(
        self, tmp_path: Path
    ) -> None:
        store = _seed_store(tmp_path / "idx", with_instruments=False)
        d1 = date(2025, 5, 6)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        assert fetch_index_daily_range(
            client=empty_client,
            start_date=d1,
            end_date=d1,
            index_codes=("000300.SH", "000905.SH"),
            reference_store=store,
        ).is_empty()
        assert fetch_index_valuation_range(
            client=empty_client,
            start_date=d1,
            end_date=d1,
            index_codes=("000300.SH", "000905.SH"),
            reference_store=store,
        ).is_empty()

        # Partial hit: 000300.SH returns data, 000905.SH returns empty
        def _handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
            if params.get("ts_code") != "000300.SH":
                return pl.DataFrame()
            if api == "index_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["000300.SH"],
                        "trade_date": ["20250506"],
                        "open": [3800.0],
                        "high": [3850.0],
                        "low": [3780.0],
                        "close": [3820.0],
                        "pre_close": [3790.0],
                        "vol": [1000.0],
                        "amount": [5000.0],
                        "pct_chg": [0.79],
                    }
                )
            if api == "index_dailybasic":
                return pl.DataFrame(
                    {
                        "ts_code": ["000300.SH"],
                        "trade_date": ["20250506"],
                        "total_mv": [5e13],
                        "float_mv": [4e13],
                        "pe": [12.5],
                        "pe_ttm": [12.1],
                        "pb": [1.3],
                        "turnover_rate": [0.8],
                    }
                )
            return pl.DataFrame()

        client = _as_client(_DispatchTushareClient(_handler))
        idx_df = fetch_index_daily_range(
            client=client,
            start_date=d1,
            end_date=d1,
            index_codes=("000300.SH", "000905.SH"),
            reference_store=store,
        )
        assert idx_df.height == 1
        assert idx_df["change_rate"][0] == pytest.approx(0.0079)

        val_df = fetch_index_valuation_range(
            client=client,
            start_date=d1,
            end_date=d1,
            index_codes=("000300.SH", "000905.SH"),
            reference_store=store,
        )
        assert val_df.height == 1
        assert val_df["turnover_rate"][0] == pytest.approx(0.008)

    def test_index_futures_basis_empty_and_valid(self, tmp_path: Path) -> None:
        store = _seed_store(tmp_path / "fut", with_instruments=False)
        d1 = date(2025, 5, 6)
        settings = DataSourceSettings(tushare_token="test-token")
        spot = pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "trade_date": [d1],
                "close": [3800.0],
            }
        )

        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))
        assert fetch_index_futures_basis_range(
            settings=settings,
            client=empty_client,
            start_date=d1,
            end_date=d1,
            spot_index_daily=spot,
            reference_store=store,
        ).is_empty()

        def _fut_handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
            if api == "fut_daily" and params.get("ts_code") == "IF.CFX":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX"],
                        "trade_date": ["20250506"],
                        "close": [3790.0],
                        "settle": [3792.0],
                        "vol": [50000.0],
                        "oi": [120000.0],
                    }
                )
            return pl.DataFrame()

        basis_df = fetch_index_futures_basis_range(
            settings=settings,
            client=_as_client(_DispatchTushareClient(_fut_handler)),
            start_date=d1,
            end_date=d1,
            spot_index_daily=spot,
            reference_store=store,
        )
        assert basis_df.height == 1
        assert basis_df["instrument_id"][0] == store.resolve_instrument_id("IF")
        assert basis_df["basis"][0] == pytest.approx(-10.0)


class TestFinancialAndEarningsFetchers:
    """Tests for financial raw/fina/ttm and earnings_events fetchers."""

    def test_financial_raw_balance_cashflow_empty_and_unknown_branches(
        self, tmp_path: Path
    ) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        assert _normalize_fina_indicator_parts([], pl.DataFrame()).is_empty()
        assert fetch_equity_fina_indicator_year(
            client=empty_client, reference_store=empty_store, year=2025
        ).is_empty()
        raw_e, fina_e = fetch_equity_financial_raw_year(
            client=empty_client, reference_store=empty_store, year=2025
        )
        assert raw_e.is_empty()
        assert fina_e.is_empty()

        # All APIs empty -> raw_parts empty
        raw_none, fina_none = fetch_equity_financial_raw_year(
            client=empty_client, reference_store=store, year=2025
        )
        assert raw_none.is_empty()
        assert fina_none.is_empty()

        # Unknown ts_code in balancesheet + cashflow -> raw_joined empty
        def _unknown_stmt(api: str, params: dict[str, Any]) -> pl.DataFrame:
            if params.get("period") != "20250331":
                return pl.DataFrame()
            if api == "balancesheet_vip":
                return pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250425"],
                        "f_ann_date": ["20250425"],
                        "end_date": ["20250331"],
                        "report_type": [1],
                        "update_flag": [0],
                        "total_assets": [1000.0],
                        "total_liab": [400.0],
                        "total_hldr_eqy_exc_min_int": [600.0],
                    }
                )
            if api == "cashflow_vip":
                return pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250425"],
                        "f_ann_date": ["20250425"],
                        "end_date": ["20250331"],
                        "report_type": [1],
                        "update_flag": [0],
                        "n_cashflow_act": [120.0],
                    }
                )
            return pl.DataFrame()

        raw_unk, _ = fetch_equity_financial_raw_year(
            client=_as_client(_DispatchTushareClient(_unknown_stmt)),
            reference_store=store,
            year=2025,
        )
        assert raw_unk.is_empty()

        # Empty raw frames into TTM builder returns empty schema
        assert fetch_equity_financial_ttm_from_raw(
            raw_frames=[pl.DataFrame()], fina_frames=[], reference_store=store
        ).is_empty()

    def test_earnings_events_all_branches(self, tmp_path: Path) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 4, 15)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        assert fetch_equity_earnings_events_range(
            client=empty_client, reference_store=empty_store, start_date=d1, end_date=d1
        ).is_empty()
        assert fetch_equity_earnings_events_range(
            client=empty_client, reference_store=store, start_date=d1, end_date=d1
        ).is_empty()

        def _earnings_handler(api: str, _p: dict[str, Any]) -> pl.DataFrame:
            if api == "forecast_vip":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20250415"],
                        "end_date": ["20250331"],
                        "p_change_min": [10.0],
                        "p_change_max": [25.0],
                        "net_profit_min": [1000.0],
                        "net_profit_max": [1200.0],
                        # Omit summary to hit _opt_str missing-column branch
                    }
                )
            if api == "express_vip":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20250416"],
                        "end_date": ["20250331"],
                        "revenue": [5e9],
                        "n_income": [1e9],
                        "perf_summary": ["steady growth"],
                    }
                )
            return pl.DataFrame()

        events = fetch_equity_earnings_events_range(
            client=_as_client(_DispatchTushareClient(_earnings_handler)),
            reference_store=store,
            start_date=d1,
            end_date=date(2025, 4, 20),
        )
        assert events.height == 2
        assert set(events["event_type"].to_list()) == {"forecast", "express"}


class TestSmartMoneyAndReferenceFetchers:
    """Tests for limit_list, margin, share_float, repurchase, dividend, industry."""

    def test_limit_list_and_pledge_margin_all_branches(self, tmp_path: Path) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 5, 6)
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        for fn in (
            fetch_smart_limit_list_dates,
            fetch_eq_margin_daily_dates,
            fetch_corp_equity_pledge_weekly_dates,
        ):
            assert fn(
                client=empty_client, reference_store=store, trade_dates=()
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=empty_store, trade_dates=(d1,)
            ).is_empty()
            assert fn(
                client=empty_client, reference_store=store, trade_dates=(d1,)
            ).is_empty()

        unknown_client = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {"ts_code": ["999999.SZ"], "trade_date": ["20250506"]}
                )
            )
        )
        assert fetch_smart_limit_list_dates(
            client=unknown_client, reference_store=store, trade_dates=(d1,)
        ).is_empty()
        assert fetch_eq_margin_daily_dates(
            client=unknown_client, reference_store=store, trade_dates=(d1,)
        ).is_empty()
        assert fetch_corp_equity_pledge_weekly_dates(
            client=unknown_client, reference_store=store, trade_dates=(d1,)
        ).is_empty()

        # Valid limit_list (both with and without open_times/limit_times columns)
        limit_with_cols = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "limit": ["U"],
                        "close": [12.1],
                        "pct_chg": [10.0],
                        "amount": [5e8],
                        "limit_amount": [1e8],
                        "open_times": [1],
                        "limit_times": [2],
                    }
                )
            )
        )
        out_lim = fetch_smart_limit_list_dates(
            client=limit_with_cols, reference_store=store, trade_dates=(d1,)
        )
        assert out_lim.height == 1
        assert out_lim["limit_type"][0] == "U"
        assert out_lim["limit_turnover_amount"][0] == pytest.approx(1e8)
        assert out_lim["limit_times"][0] == 2

        limit_no_optional = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "limit": ["Z"],
                        "close": [12.1],
                    }
                )
            )
        )
        out_lim2 = fetch_smart_limit_list_dates(
            client=limit_no_optional, reference_store=store, trade_dates=(d1,)
        )
        assert out_lim2["limit_type"][0] == "Z"
        assert out_lim2["open_times"][0] is None
        assert out_lim2["limit_times"][0] is None

        # local-214 D3: missing/invalid limit flag is dropped (never fabricated as 'U').
        limit_missing_flag = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "close": [12.1],
                    }
                )
            )
        )
        assert fetch_smart_limit_list_dates(
            client=limit_missing_flag, reference_store=store, trade_dates=(d1,)
        ).is_empty()

        # Valid margin_detail
        margin_client = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "rzye": [1e9],
                        "rqye": [2e7],
                        "rzmre": [5e7],
                        "rqmcl": [1e5],
                    }
                )
            )
        )
        out_m = fetch_eq_margin_daily_dates(
            client=margin_client, reference_store=store, trade_dates=(d1,)
        )
        assert out_m.height == 1
        assert out_m["margin_buy_balance"][0] == pytest.approx(1e9)

    def test_share_float_repurchase_dividend_industry_and_holder_branches(
        self, tmp_path: Path
    ) -> None:
        empty_store = _seed_store(tmp_path / "empty", with_instruments=False)
        store = _seed_store(tmp_path / "pop", with_instruments=True)
        d1 = date(2025, 5, 6)
        settings = DataSourceSettings(tushare_token="test-token")
        empty_client = _as_client(_DispatchTushareClient(lambda _a, _p: pl.DataFrame()))

        # share_float: empty store, empty raw, unknown ts_code
        assert fetch_smart_share_float_range(
            client=empty_client, reference_store=empty_store, start_date=d1, end_date=d1
        ).is_empty()
        assert fetch_smart_share_float_range(
            client=empty_client, reference_store=store, start_date=d1, end_date=d1
        ).is_empty()
        unk_float = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250506"],
                        "float_date": ["20250510"],
                    }
                )
            )
        )
        assert fetch_smart_share_float_range(
            client=unk_float, reference_store=store, start_date=d1, end_date=d1
        ).is_empty()

        # repurchase: empty store, empty raw, unknown ts_code, valid
        assert fetch_smart_repurchase_range(
            client=empty_client, reference_store=empty_store, start_date=d1, end_date=d1
        ).is_empty()
        assert fetch_smart_repurchase_range(
            client=empty_client, reference_store=store, start_date=d1, end_date=d1
        ).is_empty()
        unk_rep = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250506"],
                        "end_date": ["20250510"],
                        "exp_date": ["20251231"],
                    }
                )
            )
        )
        assert fetch_smart_repurchase_range(
            client=unk_rep, reference_store=store, start_date=d1, end_date=d1
        ).is_empty()
        valid_rep = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20250506"],
                        "end_date": ["20250510"],
                        "exp_date": ["20251231"],
                        "proc": ["实施"],
                        "vol": [10000.0],
                        "amount": [120000.0],
                    }
                )
            )
        )
        out_rep = fetch_smart_repurchase_range(
            client=valid_rep, reference_store=store, start_date=d1, end_date=d1
        )
        assert out_rep.height == 1
        assert out_rep["amount"][0] == pytest.approx(120000.0)

        # ref_dividend: empty store, empty raw, unknown ts_code, valid
        assert fetch_ref_dividend_range(
            client=empty_client, reference_store=empty_store, target_date=d1
        ).is_empty()
        assert fetch_ref_dividend_range(
            client=empty_client, reference_store=store, target_date=d1
        ).is_empty()
        unk_div = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250506"],
                        "ex_date": ["20250520"],
                        "record_date": ["20250519"],
                        "pay_date": ["20250521"],
                    }
                )
            )
        )
        assert fetch_ref_dividend_range(
            client=unk_div, reference_store=store, target_date=d1
        ).is_empty()
        valid_div = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20250506"],
                        "ex_date": ["20250520"],
                        "record_date": ["20250519"],
                        "pay_date": ["20250521"],
                        "cash_div_tax": [0.5],
                        "stk_div": [0.0],
                        "div_proc": ["实施"],
                    }
                )
            )
        )
        out_div = fetch_ref_dividend_range(
            client=valid_div, reference_store=store, target_date=d1
        )
        assert out_div.height == 1
        assert out_div["cash_div_per_share_pretax"][0] == pytest.approx(0.5)

        # ref_industry_member: empty store, empty raw, unknown ts_code, valid
        assert fetch_ref_industry_member(
            client=empty_client, reference_store=empty_store
        ).is_empty()
        assert fetch_ref_industry_member(
            client=empty_client, reference_store=store
        ).is_empty()
        unk_ind = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "l1_code": ["801780"],
                        "l1_name": ["银行"],
                        "in_date": ["20200101"],
                        "out_date": [None],
                    }
                )
            )
        )
        assert fetch_ref_industry_member(
            client=unk_ind, reference_store=store
        ).is_empty()
        valid_ind = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "l1_code": ["801780"],
                        "l1_name": ["银行"],
                        "in_date": ["20200101"],
                        "out_date": [None],
                    }
                )
            )
        )
        out_ind = fetch_ref_industry_member(client=valid_ind, reference_store=store)
        assert out_ind.height == 2
        assert set(out_ind["taxonomy"].to_list()) == {"sw_2021", "sw_pit"}
        assert out_ind["l1_code"].unique().to_list() == ["801780"]

        # fetch_smart_holder_window: empty stock master AND unknown ts_code
        unk_holder = _as_client(
            _DispatchTushareClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "ann_date": ["20250506"],
                        "end_date": ["20250430"],
                        "holder_num": [12345.0],
                    }
                )
            )
        )
        assert fetch_smart_holder_window(
            settings=settings,
            client=unk_holder,
            reference_store=empty_store,
            target_date=d1,
            kind="number",
        ).is_empty()
        assert fetch_smart_holder_window(
            settings=settings,
            client=unk_holder,
            reference_store=store,
            target_date=d1,
            kind="number",
        ).is_empty()
