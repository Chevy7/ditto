"""Coverage unit tests for Data Layer v2 runtime helpers (lake_v2_runtime)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import (
    _fetch_bootstrap_instruments,
    _fetch_fred_bootstrap_range,
    _fetch_ttm_bootstrap,
    _FinBootstrapState,
    _load_bootstrap_index_spot,
    _resolve_bootstrap_lake_reader,
    build_lake_bootstrap_fetchers,
    build_lake_wave_handlers,
)
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


class _StubCnBondProvider:
    def fetch(self, *, start_date: date, end_date: date) -> CnBondYieldFetchResult:
        _ = start_date
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [0.017],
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


def _seed_stores(state_root: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    days: list[tuple[date, bool]] = []
    cur = date(2025, 1, 1)
    while cur <= date(2025, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3_000_001,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=5_000_001,
                ts_code="IF.CFX",
                ticker="IF",
                name="沪深300股指期货",
                asset_class="futures",
                exchange="CFFEX",
                is_active=True,
            ),
        ]
    )
    return ref_store, catalog_store


class TestLakeV2RuntimeCoverage:
    """Branch coverage for wave basis batch, bootstrap helpers, and dispatch."""

    def test_wave_handler_index_futures_basis_batch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ref_store, catalog_store = _seed_stores(tmp_path / "state")
        settings = DataSourceSettings(tushare_token="test-token")

        class _BasisClient:
            def __init__(self, **_kwargs: Any) -> None:
                pass

            def __enter__(self) -> _BasisClient:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def query(
                self, api_name: str, fields: str = "", **params: Any
            ) -> pl.DataFrame:
                _ = fields
                if api_name == "index_daily" and params.get("ts_code") == "000300.SH":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000300.SH"],
                            "trade_date": ["20250506"],
                            "open": [3800.0],
                            "high": [3820.0],
                            "low": [3790.0],
                            "close": [3810.0],
                            "pre_close": [3800.0],
                            "vol": [1000.0],
                            "amount": [5000.0],
                            "pct_chg": [0.26],
                        }
                    )
                if api_name == "fut_daily" and params.get("ts_code") == "IF.CFX":
                    return pl.DataFrame(
                        {
                            "ts_code": ["IF.CFX"],
                            "trade_date": ["20250506"],
                            "close": [3800.0],
                            "settle": [3802.0],
                            "vol": [50000.0],
                            "oi": [100000.0],
                        }
                    )
                return pl.DataFrame()

        monkeypatch.setattr(
            "ditto_data.services.lake_runtime.TushareClient", _BasisClient
        )
        # Without source_settings, only keyless datasets register
        minimal_handlers = build_lake_wave_handlers(
            reference_store=ref_store,
            catalog_store=catalog_store,
            cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
            source_settings=None,
        )
        assert set(minimal_handlers.keys()) == {
            "rate_cn_yield_daily",
            "macro_cn_indicator_vintages",
            "crypto_bar_daily",
            "fut_global_bar_daily",
        }

        handlers = build_lake_wave_handlers(
            reference_store=ref_store,
            catalog_store=catalog_store,
            cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
            source_settings=settings,
        )
        batch = handlers["fut_index_basis_daily"](date(2025, 5, 6))
        assert batch.partition_key == "all"
        assert batch.frame.height == 1
        assert int(batch.frame["instrument_id"][0]) == ref_store.resolve_instrument_id(
            "IF"
        )

    def test_bootstrap_instruments_handles_stock_basic_exception_gracefully(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = ReferenceStore(tmp_path / "state")
        settings = DataSourceSettings(tushare_token="test-token")

        class _PartialFailClient:
            def __init__(self, **_kwargs: Any) -> None:
                pass

            def __enter__(self) -> _PartialFailClient:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def query(
                self, api_name: str, fields: str = "", **params: Any
            ) -> pl.DataFrame:
                _ = fields
                if api_name == "stock_basic":
                    if params.get("list_status") == "P":
                        raise RuntimeError("transient upstream failure")
                    if params.get("list_status") == "D":
                        return pl.DataFrame()
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ"],
                            "symbol": ["000001"],
                            "name": ["平安银行"],
                            "exchange": ["SZSE"],
                            "market": ["主板"],
                            "list_date": ["19910403"],
                            "delist_date": [None],
                            "list_status": ["L"],
                        }
                    )
                return pl.DataFrame()

        monkeypatch.setattr(
            "ditto_data.services.lake_runtime.TushareClient", _PartialFailClient
        )
        # B22: any stock_basic/etf_basic segment failure fails closed (no swallow).
        with pytest.raises(RuntimeError, match="transient upstream failure"):
            _fetch_bootstrap_instruments(store, settings)

    def test_resolve_bootstrap_lake_reader_and_fred_without_key(
        self, tmp_path: Path
    ) -> None:
        # No fred_api_key -> returns empty DataFrame immediately
        assert _fetch_fred_bootstrap_range(
            DataSourceSettings(tushare_token="tok", fred_api_key=""),
            date(2025, 1, 1),
            date(2025, 1, 31),
        ).is_empty()

        # No candidate lake dir exists -> returns None
        store_no_lake = LakeCatalogStore(tmp_path / "isolated" / "state")
        assert _resolve_bootstrap_lake_reader(store_no_lake, None) is None

        # Second candidate (<state_parent>/data/lake) resolves LakePartitionReader
        nested_lake = tmp_path / "nested" / "data" / "lake"
        nested_lake.mkdir(parents=True)
        store_nested = LakeCatalogStore(tmp_path / "nested" / "state")
        resolved = _resolve_bootstrap_lake_reader(store_nested, None)
        assert resolved is not None
        assert resolved.lake_root == nested_lake

    def test_load_bootstrap_index_spot_uncovered_empty_and_future_years(
        self, tmp_path: Path
    ) -> None:
        ref_store, catalog_store = _seed_stores(tmp_path / "state")
        lake_root = tmp_path / "lake"
        writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
        reader = LakePartitionReader(lake_root=lake_root)

        # Write empty 2023 partition so `if not part.is_empty()` takes False branch
        writer.write_partition(
            "idx_bar_daily",
            pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "open": pl.Float64,
                    "high": pl.Float64,
                    "low": pl.Float64,
                    "close": pl.Float64,
                    "pre_close": pl.Float64,
                    "volume": pl.Float64,
                    "amount": pl.Float64,
                    "change_rate": pl.Float64,
                }
            ),
            partition_key="2023",
        )

        class _SpotClient:
            def query(
                self, api_name: str, fields: str = "", **params: Any
            ) -> pl.DataFrame:
                _ = (api_name, fields)
                # Return data for 2024 only, empty for 2023
                if params.get("ts_code") == "000300.SH" and str(
                    params.get("start_date", "")
                ).startswith("2024"):
                    return pl.DataFrame(
                        {
                            "ts_code": ["000300.SH"],
                            "trade_date": ["20240506"],
                            "open": [3600.0],
                            "high": [3620.0],
                            "low": [3590.0],
                            "close": [3610.0],
                            "pre_close": [3600.0],
                            "vol": [1000.0],
                            "amount": [4000.0],
                            "pct_chg": [0.28],
                        }
                    )
                return pl.DataFrame()

        # 2023: empty parquet -> refetch empty; 2024: refetch hit; 2099: future skipped
        spot = _load_bootstrap_index_spot(
            client=cast(TushareClient, _SpotClient()),
            acc_index_by_year={},
            fetched_index_years=set(),
            expected_years=(2023, 2024, 2099),
            lake_reader=reader,
            reference_store=ref_store,
        )
        assert spot.height == 1
        assert spot["trade_date"][0] == date(2024, 5, 6)

        # When all uncovered years yield empty -> returns empty pl.DataFrame()
        empty_spot = _load_bootstrap_index_spot(
            client=cast(TushareClient, _SpotClient()),
            acc_index_by_year={},
            fetched_index_years=set(),
            expected_years=(2023, 2099),
            lake_reader=None,
            reference_store=ref_store,
        )
        assert empty_spot.is_empty()

    def test_fetch_ttm_bootstrap_reload_branches(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ref_store, catalog_store = _seed_stores(tmp_path / "state")
        lake_root = tmp_path / "lake"
        writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
        reader = LakePartitionReader(lake_root=lake_root)
        settings = DataSourceSettings(tushare_token="test-token")

        # Stub TushareClient BEFORE calling _fetch_ttm_bootstrap so unit tests
        # never construct a live client or hit the Tushare rate limiter.
        class _EmptyFinaClient:
            def __init__(self, **_kwargs: Any) -> None:
                pass

            def __enter__(self) -> _EmptyFinaClient:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def query(
                self, api_name: str, fields: str = "", **params: Any
            ) -> pl.DataFrame:
                _ = (api_name, fields, params)
                return pl.DataFrame()

        monkeypatch.setattr(
            "ditto_data.services.lake_runtime.TushareClient", _EmptyFinaClient
        )

        # No lake_reader & empty accumulators -> returns empty TTM frame
        assert _fetch_ttm_bootstrap(
            reference_store=ref_store,
            catalog_store=catalog_store,
            source_settings=settings,
            fin_state=_FinBootstrapState(
                acc_fin_raw_by_year={},
                acc_fina_ind_by_year={},
                fetched_fin_years=set(),
                expected_years=(2025,),
            ),
            lake_reader=None,
        ).is_empty()

        # Write empty partition for 2024 and non-empty partition for 2025 (2023 absent)
        empty_raw = pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "period_end_date": pl.Date,
                "first_ann_date": pl.Date,
                "ann_date": pl.Date,
                "available_date": pl.Date,
                "statement_type": pl.String,
                "report_type": pl.Int64,
                "update_flag": pl.Int64,
                "total_revenue": pl.Float64,
                "operating_profit": pl.Float64,
                "net_profit_parent": pl.Float64,
                "basic_eps": pl.Float64,
                "total_assets": pl.Float64,
                "total_liabilities": pl.Float64,
                "parent_equity": pl.Float64,
                "operating_cash_flow": pl.Float64,
            }
        )
        writer.write_partition(
            "fin_statement_vintages", empty_raw, partition_key="2024"
        )
        non_empty_raw = pl.DataFrame(
            {
                "instrument_id": [1_000_001],
                "period_end_date": [date(2025, 3, 31)],
                "first_ann_date": [date(2025, 4, 21)],
                "ann_date": [date(2025, 4, 21)],
                "available_date": [date(2025, 4, 22)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1000.0],
                "operating_profit": [200.0],
                "net_profit_parent": [150.0],
                "basic_eps": [0.5],
                "total_assets": [5000.0],
                "total_liabilities": [2000.0],
                "parent_equity": [3000.0],
                "operating_cash_flow": [180.0],
            }
        )
        writer.write_partition(
            "fin_statement_vintages", non_empty_raw, partition_key="2025"
        )

        # Empty fina_indicator_vip exercises `if not fina_y.is_empty()` False branch
        ttm = _fetch_ttm_bootstrap(
            reference_store=ref_store,
            catalog_store=catalog_store,
            source_settings=settings,
            fin_state=_FinBootstrapState(
                acc_fin_raw_by_year={},
                acc_fina_ind_by_year={},
                fetched_fin_years=set(),
                expected_years=(2023, 2024, 2025),
            ),
            lake_reader=reader,
        )
        assert ttm.height == 1
        assert ttm["revenue_q"][0] == pytest.approx(1000.0)

    def test_bootstrap_fetchers_explicit_dataset_keys_and_dispatch_entries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ref_store, catalog_store = _seed_stores(tmp_path / "state")
        settings = DataSourceSettings(tushare_token="test-token", fred_api_key="")

        class _DispatchClient:
            def __init__(self, **_kwargs: Any) -> None:
                pass

            def __enter__(self) -> _DispatchClient:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def query_each(
                self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
            ) -> list[pl.DataFrame]:
                return [query_one(self, item) for item in items]

            def query(
                self, api_name: str, fields: str = "", **params: Any
            ) -> pl.DataFrame:
                _ = fields
                # 2025 returns valid index_daily + financial rows; 2024 returns empty
                if api_name == "index_daily" and params.get("ts_code") == "000300.SH":
                    if str(params.get("start_date", "")).startswith("2025"):
                        return pl.DataFrame(
                            {
                                "ts_code": ["000300.SH"],
                                "trade_date": ["20250506"],
                                "open": [3800.0],
                                "high": [3820.0],
                                "low": [3790.0],
                                "close": [3810.0],
                                "pre_close": [3800.0],
                                "vol": [1000.0],
                                "amount": [5000.0],
                                "pct_chg": [0.26],
                            }
                        )
                    return pl.DataFrame()
                if api_name == "income_vip" and params.get("period") == "20250331":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ"],
                            "ann_date": ["20250421"],
                            "f_ann_date": ["20250421"],
                            "end_date": ["20250331"],
                            "report_type": [1],
                            "update_flag": [0],
                            "total_revenue": [1000.0],
                            "operate_profit": [200.0],
                            "n_income_attr_p": [150.0],
                            "basic_eps": [0.5],
                        }
                    )
                if (
                    api_name == "fina_indicator_vip"
                    and params.get("period") == "20250331"
                ):
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ"],
                            "ann_date": ["20250421"],
                            "end_date": ["20250331"],
                            "update_flag": [0],
                            "profit_dedt": [140.0],
                        }
                    )
                return pl.DataFrame()

        monkeypatch.setattr(
            "ditto_data.services.lake_runtime.TushareClient", _DispatchClient
        )
        fetchers = build_lake_bootstrap_fetchers(
            reference_store=ref_store,
            catalog_store=catalog_store,
            cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
            source_settings=settings,
            year_range=(2024, 2025),
            dataset_keys=("idx_bar_daily", "fin_statement_vintages", "eq_bar_daily"),
        )
        assert fetchers.dataset_keys == (
            "idx_bar_daily",
            "fin_statement_vintages",
            "eq_bar_daily",
        )

        # Non-empty & empty idx_bar_daily years
        assert fetchers.yearly_dataset_fetcher("idx_bar_daily", 2025).height == 1
        assert fetchers.yearly_dataset_fetcher("idx_bar_daily", 2024).is_empty()

        # Non-empty & empty fin_statement_vintages years populate both accumulators
        assert (
            fetchers.yearly_dataset_fetcher("fin_statement_vintages", 2025).height == 1
        )
        assert fetchers.yearly_dataset_fetcher(
            "fin_statement_vintages", 2024
        ).is_empty()

        # Exercises _open_days + _ts lambdas across daily/range datasets
        assert fetchers.yearly_dataset_fetcher("eq_bar_daily", 2025).is_empty()
        assert fetchers.yearly_dataset_fetcher("eq_bar_daily", 2099).is_empty()
        assert fetchers.yearly_dataset_fetcher("idx_valuation_daily", 2025).is_empty()
        assert fetchers.yearly_dataset_fetcher(
            "macro_us_indicator_vintages", 2025
        ).is_empty()
        assert fetchers.yearly_dataset_fetcher("nonexistent_key", 2025).is_empty()
