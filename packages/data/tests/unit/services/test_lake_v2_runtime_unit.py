"""Unit tests for Data Layer v2 runtime, wave handlers, bootstrap, and proxy probe."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.config import DataSourceSettings
from ditto_data.services.lake_v2_runtime import (
    build_lake_v2_bootstrap_fetchers,
    build_lake_v2_runtime,
    build_lake_v2_wave_handlers,
    run_readonly_proxy_probe,
)
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
)
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore


class _StubCnBondProvider:
    def fetch(self, *, start_date: date, end_date: date) -> CnBondYieldFetchResult:
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [0.0165],
                    "frequency": ["daily"],
                    "source": ["eastmoney"],
                }
            ),
            provider_used="eastmoney",
            degraded=False,
            severity="OK",
            carry_forward_days=0,
            degraded_reason=None,
        )


class _StubTushareClient:
    def __init__(self, **_kwargs: Any) -> None:
        pass

    def __enter__(self) -> _StubTushareClient:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        del fields, params
        responses: dict[str, pl.DataFrame] = {
            "trade_cal": pl.DataFrame(
                {
                    "cal_date": ["20260605", "2026-06-06", None, "bad"],
                    "is_open": [1, 0, 0, 0],
                }
            ),
            "stock_basic": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600519.SH"],
                    "symbol": ["000001", "600519"],
                    "name": ["平安银行", "贵州茅台"],
                    "exchange": ["SZSE", "SSE"],
                    "market": ["主板", "主板"],
                    "list_date": ["19910403", "20010827"],
                    "delist_date": [None, None],
                    "list_status": ["L", "L"],
                }
            ),
            "fund_basic": pl.DataFrame(
                {
                    "ts_code": ["510300.SH", "163406.SZ"],
                    "name": ["华泰柏瑞沪深300ETF", "兴全合润LOF"],
                    "market": ["E", "E"],
                    "list_date": ["20120528", "20100422"],
                    "delist_date": [None, None],
                    "status": ["L", "L"],
                }
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                {
                    "trade_date": ["20260605"],
                    "ts_code": ["881101.TI"],
                    "industry": ["银行"],
                    "lead_stock": ["平安银行"],
                    "pct_change": [1.2],
                    "company_num": [42],
                    "net_buy_amount": [20.0],
                    "net_sell_amount": [18.0],
                    "net_amount": [2.0],
                }
            ),
            "stk_holdernumber": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "999999.SZ"],
                    "ann_date": ["20260605", "20260605"],
                    "end_date": ["20260531", "20260531"],
                    "holder_num": [300_000.0, 100_000.0],
                }
            ),
            "stk_holdertrade": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260605"],
                    "holder_name": ["股东甲"],
                    "holder_type": ["C"],
                    "in_de": ["IN"],
                    "change_vol": [500_000.0],
                    "change_ratio": [0.5],
                    "after_share": [10_000_000.0],
                    "after_ratio": [5.0],
                    "avg_price": [11.5],
                    "total_share": [200_000_000.0],
                }
            ),
        }
        return responses.get(api_name, pl.DataFrame())


class _StubFredAdapter:
    def __init__(self, *, api_key: str) -> None:
        self._api_key = api_key

    def __enter__(self) -> _StubFredAdapter:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def fetch_alfred_vintages(
        self,
        codes: list[str],
        *,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        del codes, start_date
        return pl.DataFrame(
            {
                "indicator_code": ["US_BOND_YIELD_10Y"],
                "series_id": ["DGS10"],
                "obs_date": [date.fromisoformat(end_date)],
                "realtime_start": [date.fromisoformat(end_date)],
                "realtime_end": [date(9999, 12, 31)],
                "value": [0.042],
                "need_pit": [False],
                "frequency": ["daily"],
                "unit": ["decimal"],
            }
        )


@pytest.mark.unit
def test_build_lake_v2_wave_handlers_and_bootstrap_fetchers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ditto_data.services.lake_v2_runtime.TushareClient", _StubTushareClient
    )
    monkeypatch.setattr(
        "ditto_data.services.lake_v2_runtime.MacroFredAdapter", _StubFredAdapter
    )

    bundle = build_lake_v2_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    store: StateControlStore = bundle.control_store
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
            )
        ]
    )

    settings = DataSourceSettings(
        tushare_token="tok-demo",
        fred_api_key="fred-demo",
    )
    bond_stub = cast(CnBondYieldProvider, _StubCnBondProvider())
    handlers = build_lake_v2_wave_handlers(
        control_store=store,
        cn_bond_provider=bond_stub,
        source_settings=settings,
    )
    assert {
        "equity_daily",
        "equity_daily_basic",
        "etf_daily",
        "index_daily",
        "index_valuation",
        "index_futures_basis",
        "macro_cn_macro",
        "macro_us_fred",
        "smart_industry_flow",
        "smart_holder_number",
        "smart_holder_trade",
    }.issubset(set(handlers))

    day = date(2026, 6, 5)
    assert handlers["macro_cn_macro"](day).frame.height == 1
    assert handlers["macro_us_fred"](day).frame.height == 1
    assert handlers["smart_industry_flow"](day).frame.height == 1

    hn_batch = handlers["smart_holder_number"](day)
    assert hn_batch.frame["instrument_id"].to_list() == [1001]
    ht_batch = handlers["smart_holder_trade"](day)
    assert ht_batch.frame["instrument_id"].to_list() == [1001]

    # Bootstrap fetchers require tushare_token
    with pytest.raises(ValueError, match="Tushare token"):
        build_lake_v2_bootstrap_fetchers(
            control_store=store,
            cn_bond_provider=bond_stub,
            source_settings=DataSourceSettings(tushare_token=""),
            start_year=2025,
            end_year=2026,
        )

    fetchers = build_lake_v2_bootstrap_fetchers(
        control_store=store,
        cn_bond_provider=bond_stub,
        source_settings=settings,
        start_year=2025,
        end_year=2026,
    )
    assert "macro_cn_macro" in fetchers.dataset_keys
    assert "macro_us_fred" in fetchers.dataset_keys
    assert "equity_daily" in fetchers.dataset_keys
    assert "equity_financial_ttm" in fetchers.dataset_keys
    cal_rows = list(fetchers.calendar_fetcher())
    assert cal_rows == [(date(2026, 6, 5), True), (date(2026, 6, 6), False)]

    inst_rows = list(fetchers.instrument_fetcher())
    by_code = {r.ts_code: r for r in inst_rows}
    assert by_code["000001.SZ"].instrument_id == 1001
    assert by_code["600519.SH"].asset_class == "stock"
    assert by_code["510300.SH"].asset_class == "etf"
    assert "163406.SZ" not in by_code  # LOF filtered out

    assert fetchers.yearly_dataset_fetcher("macro_cn_macro", 2026).height == 1
    assert fetchers.yearly_dataset_fetcher("macro_us_fred", 2026).height == 1
    assert fetchers.yearly_dataset_fetcher("unknown_key", 2026).is_empty()


@pytest.mark.unit
def test_run_readonly_proxy_probe_requires_explicit_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="token"):
        run_readonly_proxy_probe(base_url="https://t.xiaodefa.top/", token="  ")

    class _StubProbeReport:
        def to_dict(self) -> dict[str, object]:
            return {"ok": True, "endpoints": 5}

    class _StubProbe:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(self, *, probe_trade_date: date) -> _StubProbeReport:
            assert probe_trade_date == date(2026, 6, 5)
            return _StubProbeReport()

    monkeypatch.setattr(
        "ditto_data.services.lake_v2_runtime.TushareClient", _StubTushareClient
    )
    monkeypatch.setattr(
        "ditto_data.services.lake_v2_runtime.TushareProxyProbe", _StubProbe
    )

    out = run_readonly_proxy_probe(
        base_url="https://t.xiaodefa.top/",
        token="secret-tok",
        probe_date=date(2026, 6, 5),
    )
    assert out == {"ok": True, "endpoints": 5}


@pytest.mark.unit
def test_fetch_equity_daily_infers_exchange_ex_dividend_and_catches_corrupt_jump(
    tmp_path: Path,
) -> None:
    """Real ex-dividend pre_close passes without refetch; corrupt jump quarantines."""
    from ditto_data.services._lake_v2_fetchers import fetch_equity_daily_dates
    from ditto_data.sources.tushare.client import TushareClient

    store = StateControlStore(tmp_path / "ditto.sqlite")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="600261.SH",
                ticker="600261",
                name="阳光照明",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2000, 7, 20),
            ),
            InstrumentMasterRow(
                instrument_id=102,
                ts_code="000670.SZ",
                ticker="000670",
                name="盈方微",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1996, 12, 17),
            ),
        ]
    )
    refetched_codes: list[str] = []

    class _AdjClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "daily":
                td = str(params["trade_date"])
                if td == "20140619":
                    return pl.DataFrame(
                        {
                            "ts_code": ["600261.SH", "000670.SZ"],
                            "trade_date": ["20140619", "20140619"],
                            "open": [16.5, 18.0],
                            "high": [16.8, 18.5],
                            "low": [16.1, 17.9],
                            "close": [16.22, 18.41],
                            "pre_close": [16.76, 18.00],
                            "vol": [1000.0, 1000.0],
                            "amount": [10000.0, 10000.0],
                        }
                    )
                return pl.DataFrame(
                    {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": ["20140620", "20140620"],
                        "open": [10.8, 18.41],
                        "high": [10.9, 18.6],
                        "low": [10.7, 18.3],
                        "close": [10.84, 18.50],
                        "pre_close": [10.71, 18.41],
                        "vol": [1000.0, 1000.0],
                        "amount": [10000.0, 10000.0],
                    }
                )
            if api_name == "adj_factor":
                if "ts_code" in params:
                    code = str(params["ts_code"])
                    refetched_codes.append(code)
                    return pl.DataFrame(
                        {
                            "ts_code": [code, code],
                            "trade_date": ["20140619", "20140620"],
                            "adj_factor": [3.3633, 10.0899],
                        }
                    )
                td = str(params["trade_date"])
                if td == "20140619":
                    return pl.DataFrame(
                        {
                            "ts_code": ["600261.SH", "000670.SZ"],
                            "trade_date": ["20140619", "20140619"],
                            "adj_factor": [7.107, 3.3633],
                        }
                    )
                return pl.DataFrame(
                    {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": ["20140620", "20140620"],
                        "adj_factor": [10.7634, 10.0899],
                    }
                )
            return pl.DataFrame()

    frame = fetch_equity_daily_dates(
        client=cast(TushareClient, _AdjClient()),
        control_store=store,
        trade_dates=(date(2014, 6, 19), date(2014, 6, 20)),
    )
    by_pair = {
        (row["ts_code"], row["trade_date"]): row["adj_status"]
        for row in frame.iter_rows(named=True)
    }
    assert by_pair[("600261.SH", date(2014, 6, 20))] == "OK"
    assert by_pair[("000670.SZ", date(2014, 6, 20))] == "SUSPECT_JUMP"
    assert refetched_codes == ["000670.SZ"]
