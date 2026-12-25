"""Dedicated G5B-2 tests for the 34-table orthogonal Lake v2 architecture."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.descriptors.cross_market import (
    _load_prior_dominant_contracts,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.fetchers.cn_macro import (
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.ingestion.fetchers.equities import (
    build_equity_adj_refetcher,
    fetch_ref_security_status_intervals,
)
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_ref_margin_eligibility_intervals,
)
from ditto_data.ingestion.fetchers.etfs import _fetch_fund_rows_by_code
from ditto_data.ingestion.fetchers.indices_futures import fetch_ref_industry_member
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import LAKE_FIELD_CONTRACTS
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.intervals import (
    OPEN_ENDED_SENTINEL,
    build_margin_eligibility_intervals,
    build_security_status_intervals,
    build_sw_pit_industry_intervals,
    project_and_seal_intervals,
    validate_intervals_invariants,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.price_limits import (
    derive_etf_limit_flags,
    derive_stock_limit_flags,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.adj_quarantine import _fetch_single_refetch, _run_batch_refetch
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime as lake_runtime_mod
from ditto_data.services.lake_runtime import (
    _SettingsBoundRefetcher,
    build_lake_wave_handlers,
)
from ditto_data.sources.fred.adapters import macro as fred_macro_mod
from ditto_data.sources.protocols import FredMacroSyncPort
from ditto_data.sources.registry import SourceRegistry
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow


@pytest.mark.unit
def test_g5b2_34_table_registry_naming_columns_and_governance_metadata() -> None:
    """Exit criterion 1: 39 orthogonal tables, zero forbidden legacy columns."""
    assert len(LAKE_DATASET_SPECS) == 39
    assert set(LAKE_SCHEMAS) == set(LAKE_DATASET_SPECS)
    assert set(LAKE_FIELD_CONTRACTS) == set(LAKE_DATASET_SPECS)

    valid_criticality = {"C0", "C1", "C2", "C3"}
    valid_authority = {
        "statutory_exchange",
        "audited_filing",
        "official_macro",
        "vendor_modeled",
        "derived_internal",
    }
    retired_rules = {
        "etf_daily_composite",
        "index_daily_market",
        "pledge_margin_composite",
    }

    for key, spec in LAKE_DATASET_SPECS.items():
        assert not key.endswith(("_pit", "_ttm")), f"Forbidden suffix on {key}"
        assert "cross" not in key, f"Forbidden cross table {key}"
        assert spec.visibility_rule not in retired_rules, (
            f"Retired visibility_rule on {key}: {spec.visibility_rule}"
        )
        assert spec.criticality_tier in valid_criticality, key
        assert spec.authority_tier in valid_authority, key
        assert isinstance(spec.hard_dependencies, tuple), key
        assert isinstance(spec.soft_ordering_dependencies, tuple), key
        for dep in (*spec.hard_dependencies, *spec.soft_ordering_dependencies):
            assert dep in LAKE_DATASET_SPECS, f"Unknown dep {dep!r} on {key}"
        if spec.companion_coverage_anchor is not None:
            anchor_dataset, anchor_ratio = spec.companion_coverage_anchor
            assert anchor_dataset in LAKE_DATASET_SPECS
            assert 0.0 < anchor_ratio <= 1.0
        assert hasattr(spec, "max_staleness")

        cols = set(LAKE_SCHEMAS[key])
        assert "ticker" not in cols, f"Fact table {key} must not carry ticker"
        assert "source" not in cols, f"Fact table {key} must not carry source"


@pytest.mark.unit
def test_g5b2_wave_dag_dividends_before_bars_and_zero_etf_bar_rewrites() -> None:
    """Exit criteria 2 & 3: dividends precede bars; etf_bar_daily written once."""
    wave1 = WAVE_DEFINITIONS["wave1"].datasets
    wave2 = WAVE_DEFINITIONS["wave2"].datasets
    wave3 = WAVE_DEFINITIONS["wave3"].datasets
    wave4 = WAVE_DEFINITIONS["wave4"].datasets

    assert "corp_dividend_events" in wave1
    assert "etf_dividend_events" in wave1
    assert wave1.index("corp_dividend_events") < wave1.index("eq_bar_daily")
    assert wave1.index("etf_dividend_events") < wave1.index("etf_bar_daily")

    # etf_bar_daily is written ONLY in wave1 (zero rewrites in wave2/3/4).
    assert "etf_bar_daily" in wave1
    assert "etf_bar_daily" not in wave2
    assert "etf_bar_daily" not in wave3
    assert "etf_bar_daily" not in wave4

    # etf_nav_daily is cleanly separated into wave3 & wave4.
    assert "etf_nav_daily" not in wave1
    assert "etf_nav_daily" in wave3
    assert "etf_nav_daily" in wave4

    # eq_bar_daily / etf_bar_daily declare soft ordering on dividend tables.
    assert "corp_dividend_events" in (
        LAKE_DATASET_SPECS["eq_bar_daily"].soft_ordering_dependencies
    )
    assert "etf_dividend_events" in (
        LAKE_DATASET_SPECS["etf_bar_daily"].soft_ordering_dependencies
    )


@pytest.mark.unit
def test_g5b2_adj_refetcher_and_etf_by_code_use_multi_lane_query_each() -> None:
    """Exit criterion 4: adj refetch & ETF by-code fallback use query_each."""
    query_each_batches: list[list[Any]] = []

    class _MultiLaneClient:
        def query_each(
            self,
            items: list[Any],
            query_one: Callable[[Any, Any], pl.DataFrame],
        ) -> list[pl.DataFrame]:
            query_each_batches.append(list(items))
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name == "adj_factor":
                return pl.DataFrame(
                    {
                        "ts_code": [str(params["ts_code"])],
                        "trade_date": ["20260605"],
                        "adj_factor": [1.25],
                    }
                )
            if api_name == "fund_nav":
                codes = str(params["ts_code"]).split(",")
                return pl.DataFrame(
                    {
                        "ts_code": codes,
                        "nav_date": ["20260605"] * len(codes),
                        "ann_date": ["20260605"] * len(codes),
                        "unit_nav": [2.0] * len(codes),
                        "accum_nav": [2.5] * len(codes),
                    }
                )
            return pl.DataFrame()

    client = _MultiLaneClient()
    refetcher = build_equity_adj_refetcher(
        cast(TushareClient, client),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 5),
    )
    batch_fn = getattr(refetcher, "refetch_batch", None)
    assert callable(batch_fn)
    results = batch_fn(["000001.SZ", "600519.SH"])
    assert set(results) == {"000001.SZ", "600519.SH"}
    assert results["000001.SZ"]["adj_factor"].to_list() == [pytest.approx(1.25)]
    assert query_each_batches[-1] == ["000001.SZ", "600519.SH"]

    codes_two_batches = [f"{510000 + i:06d}.SH" for i in range(105)]
    nav_df = _fetch_fund_rows_by_code(
        cast(TushareClient, client),
        "fund_nav",
        "ts_code,nav_date,ann_date,unit_nav,accum_nav",
        codes_two_batches,
        start=date(2026, 6, 1),
        end=date(2026, 6, 5),
    )
    assert nav_df.height == 105
    assert len(query_each_batches) == 2
    assert len(query_each_batches[-1]) == 2


@pytest.mark.unit
def test_g5b2_doctor_8_checks_intervals_invariants_and_reference_fk(
    tmp_path: Path,
) -> None:
    """Exit criterion 5: Doctor checks include intervals & reference FK."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 6, 1) + timedelta(days=i), True) for i in range(5)],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2010, 1, 1),
                is_active=True,
            )
        ]
    )

    # Healthy _intervals + valid FK -> all 8 checks pass!
    writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "effective_from": [date(2020, 1, 1), date(2024, 1, 1)],
                "effective_to": [date(2024, 1, 1), OPEN_ENDED_SENTINEL],
                "raw_effective_from": [date(2020, 1, 1), date(2024, 1, 1)],
                "is_st": [True, False],
                "status_reason": ["*ST", "normal"],
                "available_date": [date(2020, 1, 1), date(2024, 1, 1)],
            }
        ),
        partition_key="all",
    )
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    healthy = doctor.run()
    # 8 core checks without backup_service (9 when backup_service is attached).
    assert len(healthy.checks) == 8
    check_map = {c.name: c for c in healthy.checks}
    assert {
        "sqlite_integrity",
        "sqlite_size_budget",
        "parquet_golden_lake",
        "watermarks_and_dq",
        "non_null_sla",
        "intervals_invariants",
        "reference_instrument_fk",
        "calendar_hole_audit",
    } == set(check_map)
    assert check_map["intervals_invariants"].status == "pass"
    assert check_map["reference_instrument_fk"].status == "pass"
    assert check_map["calendar_hole_audit"].status == "pass"

    # Overlapping _intervals & null effective_to fail invariants and Doctor.
    overlapping = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "effective_from": [date(2020, 1, 1), date(2023, 1, 1)],
            "effective_to": [date(2024, 1, 1), OPEN_ENDED_SENTINEL],
            "is_st": [True, False],
            "status_reason": ["*ST", "normal"],
            "available_date": [date(2020, 1, 1), date(2023, 1, 1)],
        }
    )
    assert validate_intervals_invariants(
        "ref_security_status_intervals", overlapping, group_columns=("instrument_id",)
    )
    null_end = overlapping.with_columns(
        pl.Series("effective_to", [date(2023, 1, 1), None], dtype=pl.Date)
    )
    assert validate_intervals_invariants(
        "ref_security_status_intervals", null_end, group_columns=("instrument_id",)
    )

    # Write overlapping intervals + unknown instrument_id=999999 -> Doctor fails.
    bad_path = lake_root / "ref" / "security_status_intervals.parquet"
    overlapping.with_columns(
        pl.lit(999_999, dtype=pl.Int64).alias("instrument_id")
    ).write_parquet(bad_path)
    broken = doctor.run()
    broken_map = {c.name: c for c in broken.checks}
    assert broken_map["intervals_invariants"].status == "fail"
    assert broken_map["reference_instrument_fk"].status == "fail"


@pytest.mark.unit
def test_g5b2_vectorized_limit_flags_and_sw_pit_cutover_zero_leakage() -> None:
    """Exit criterion 6: vectorized limit flags and SW 2014->2021 PIT cutover."""
    eq_df = pl.DataFrame(
        {
            "close": [11.00, 9.00, 11.00, 10.50, None],
            "high": [11.00, 9.50, 11.00, 10.60, None],
            "low": [10.50, 9.00, 11.00, 10.00, None],
            "up_limit": [11.00, 11.00, 11.00, 11.00, 11.00],
            "down_limit": [9.00, 9.00, 9.00, 9.00, 9.00],
            "is_suspended": [False, False, False, False, True],
            "limit_rule": [
                "main_10pct",
                "main_10pct",
                "main_10pct",
                "unrestricted",
                "main_10pct",
            ],
        }
    )
    eq_flagged = derive_stock_limit_flags(eq_df)
    assert eq_flagged["is_limit_up"].to_list() == [True, False, True, False, False]
    assert eq_flagged["is_limit_down"].to_list() == [False, True, False, False, False]
    assert eq_flagged["is_one_word_limit"].to_list() == [
        False,
        False,
        True,
        False,
        False,
    ]

    etf_df = pl.DataFrame(
        {
            "close": [1.100, 0.900, 1.000],
            "high": [1.100, 0.950, 1.020],
            "low": [1.100, 0.900, 0.990],
            "up_limit": [1.100, 1.100, 1.100],
            "down_limit": [0.900, 0.900, 0.900],
            "limit_rule": ["etf_10pct", "etf_10pct", "etf_10pct"],
        }
    )
    etf_flagged = derive_etf_limit_flags(etf_df)
    assert etf_flagged["is_limit_up"].to_list() == [True, False, False]
    assert etf_flagged["is_limit_down"].to_list() == [False, True, False]

    # SW 2014 -> SW 2021 cutover on 2021-12-13: zero 2021 leakage before cutover!
    sw2014 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801010.SI"],
            "l2_code": ["801011.SI"],
            "l3_code": ["850111.SI"],
            "effective_from": [date(2014, 1, 2)],
            "effective_to": [None],
        },
        schema_overrides={"effective_to": pl.Date},
    )
    sw2021 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801780.SI"],
            "l2_code": ["801782.SI"],
            "l3_code": ["857821.SI"],
            "effective_from": [
                date(2010, 1, 1)
            ],  # vendor back-dated before 2021-12-13!
            "effective_to": [None],
        },
        schema_overrides={"effective_to": pl.Date},
    )
    intervals = build_sw_pit_industry_intervals(sw2014, sw2021)
    sw_pit = intervals.filter(pl.col("taxonomy") == "sw_pit").sort("effective_from")
    assert sw_pit.height == 2
    # Pre-cutover interval uses SW2014 and is sealed at 2021-12-13.
    assert sw_pit["l1_code"][0] == "801010.SI"
    assert sw_pit["effective_to"][0] == date(2021, 12, 13)
    # Post-cutover interval starts strictly on 2021-12-13 (clamped from 2010-01-01!).
    assert sw_pit["l1_code"][1] == "801780.SI"
    assert sw_pit["effective_from"][1] == date(2021, 12, 13)
    assert sw_pit["effective_to"][1] == OPEN_ENDED_SENTINEL
    assert (
        validate_intervals_invariants(
            "ref_industry_intervals",
            intervals,
            group_columns=("taxonomy", "instrument_id"),
        )
        == []
    )


@pytest.mark.unit
def test_doctor_intervals_check_handles_multi_taxonomy_and_catches_same_taxonomy(
    tmp_path: Path,
) -> None:
    """Doctor checks overlap per (taxonomy, instrument_id) on ref_industry_intervals."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            )
        ]
    )
    sw2014 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801010.SI"],
            "l2_code": ["801011.SI"],
            "l3_code": ["850111.SI"],
            "effective_from": [date(2018, 1, 2)],
            "effective_to": [None],
        },
        schema_overrides={"effective_to": pl.Date},
    )
    sw2021 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801780.SI"],
            "l2_code": ["801782.SI"],
            "l3_code": ["857821.SI"],
            "effective_from": [date(2021, 12, 13)],
            "effective_to": [None],
        },
        schema_overrides={"effective_to": pl.Date},
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "ref_industry_intervals",
        build_sw_pit_industry_intervals(sw2014, sw2021),
        partition_key="all",
    )
    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root),
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    report_ok = doctor.run()
    checks_ok = {c.name: c for c in report_ok.checks}
    assert checks_ok["intervals_invariants"].status == "pass"

    # Corrupt with genuine same-taxonomy overlap -> Doctor MUST fail.
    bad_df = pl.DataFrame(
        {
            "taxonomy": ["sw_2021", "sw_2021"],
            "instrument_id": [1, 1],
            "l1_code": ["801780.SI", "801790.SI"],
            "l2_code": [None, None],
            "l3_code": ["801780.SI", "801790.SI"],
            "raw_effective_from": [date(2022, 1, 1), date(2022, 6, 1)],
            "effective_from": [date(2022, 1, 1), date(2022, 6, 1)],
            "effective_to": [date(2023, 1, 1), OPEN_ENDED_SENTINEL],
            "available_date": [date(2022, 1, 1), date(2022, 6, 1)],
        },
        schema_overrides={"l2_code": pl.String},
    )
    bad_df.write_parquet(lake_root / "ref" / "industry_intervals.parquet")
    report_bad = doctor.run()
    checks_bad = {c.name: c for c in report_bad.checks}
    assert checks_bad["intervals_invariants"].status == "fail"


@pytest.mark.unit
def test_fred_wave_handlers_incremental_sync_avoids_shape_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical macro_us_indicator_vintages existing partition merges cleanly."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = [(date(2026, 3, d), date(2026, 3, d).weekday() < 5) for d in range(1, 32)]
    ref_store.upsert_trading_calendar("SSE", days)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_CPI_INDEX"],
                "series_id": ["CPIAUCSL"],
                "obs_date": [date(2026, 2, 1)],
                "available_date": [date(2026, 3, 2)],
                "realtime_start": [date(2026, 3, 1)],
                "value": [310.0],
                "is_pit_revised": [True],
                "frequency": ["monthly"],
                "unit": ["index"],
            }
        ),
        partition_key="all",
    )
    reader = LakePartitionReader(lake_root)
    sync_calls = 0

    class _StubFredClient:
        def get_series_vintage_dates(self, series_id: str) -> list[str]:
            return ["2026-03-10"] if series_id == "CPIAUCSL" else []

        def close(self) -> None:
            return None

    def _fake_fetch(
        self: fred_macro_mod.MacroFredAdapter,
        codes: list[str],
        **kwargs: Any,
    ) -> pl.DataFrame:
        nonlocal sync_calls
        del self, kwargs
        if "US_CPI_INDEX" in codes:
            sync_calls += 1
            return pl.DataFrame(
                {
                    "indicator_code": ["US_CPI_INDEX"],
                    "series_id": ["CPIAUCSL"],
                    "obs_date": [date(2026, 2, 1)],
                    "realtime_start": [date(2026, 3, 10)],
                    "realtime_end": [OPEN_ENDED_SENTINEL],
                    "value": [311.0],
                    "is_pit_revised": [True],
                    "frequency": ["monthly"],
                    "unit": ["index"],
                }
            )
        if "US_BOND_YIELD_10Y" in codes:
            return pl.DataFrame(
                {
                    "indicator_code": ["US_BOND_YIELD_10Y"],
                    "series_id": ["DGS10"],
                    "obs_date": [date(2026, 3, 10)],
                    "realtime_start": [date(2026, 3, 11)],
                    "realtime_end": [OPEN_ENDED_SENTINEL],
                    "value": [0.0425],
                    "is_pit_revised": [False],
                    "frequency": ["daily"],
                    "unit": ["ratio"],
                }
            )
        return pl.DataFrame(schema=fred_macro_mod._MACRO_US_FRED_LAKE_SCHEMA)

    monkeypatch.setattr(
        fred_macro_mod.MacroFredAdapter,
        "__init__",
        lambda self, api_key="": setattr(self, "_client", _StubFredClient()),
    )
    monkeypatch.setattr(
        fred_macro_mod.MacroFredAdapter, "fetch_alfred_vintages", _fake_fetch
    )

    registry = SourceRegistry()
    registry.register_factory(
        "fred",
        FredMacroSyncPort,
        lambda: fred_macro_mod.MacroFredAdapter(api_key="dummy-key"),
    )
    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_registry=registry,
        lake_reader=reader,
    )
    macro_batch = handlers["macro_us_indicator_vintages"](date(2026, 3, 12))
    rate_batch = handlers["rate_us_yield_daily"](date(2026, 3, 12))
    assert not macro_batch.frame.is_empty()
    assert not rate_batch.frame.is_empty()
    # Shared target_date cache ensures FRED sync runs once across both handlers.
    assert sync_calls == 1


@pytest.mark.unit
def test_writer_merge_existing_reseals_intervals_and_resessionizes_events(
    tmp_path: Path,
) -> None:
    """Sequential merge_existing=True writes keep _intervals sealed & _events valid."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)

    # 1. Sequential _intervals writes (True on D1, False exit on D2) -> zero overlap.
    writer.write_partition(
        "ref_margin_eligibility_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "is_margin_buy_eligible": [True],
                "is_short_sell_eligible": [True],
                "raw_effective_from": [date(2026, 5, 11)],
                "effective_from": [date(2026, 5, 12)],
                "effective_to": [OPEN_ENDED_SENTINEL],
                "available_date": [date(2026, 5, 12)],
            }
        ),
        partition_key="all",
        merge_existing=True,
    )
    writer.write_partition(
        "ref_margin_eligibility_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "is_margin_buy_eligible": [False],
                "is_short_sell_eligible": [False],
                "raw_effective_from": [date(2026, 5, 12)],
                "effective_from": [date(2026, 5, 13)],
                "effective_to": [OPEN_ENDED_SENTINEL],
                "available_date": [date(2026, 5, 13)],
            }
        ),
        partition_key="all",
        merge_existing=True,
    )
    sealed = reader.read_partition("ref_margin_eligibility_intervals", "all").sort(
        "effective_from"
    )
    assert (
        validate_intervals_invariants(
            "ref_margin_eligibility_intervals", sealed, group_columns=("instrument_id",)
        )
        == []
    )
    assert sealed["effective_to"].to_list() == [date(2026, 5, 13), OPEN_ENDED_SENTINEL]
    assert sealed["is_margin_buy_eligible"].to_list() == [True, False]

    # 2. Sequential repurchase batches (Feb completed, May new plan) -> distinct keys.
    feb_plan = enrich_event_lifecycle_columns(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 2, 2)],
                "available_date": [date(2026, 2, 3)],
                "cutoff_date": [date(2026, 2, 1)],
                "expiration_date": [date(2026, 3, 1)],
                "stage": ["完成"],
                "repurchased_shares": [1e5],
                "amount": [1e6],
                "max_price_limit": [None],
                "min_price_limit": [None],
            },
            schema_overrides={
                "max_price_limit": pl.Float64,
                "min_price_limit": pl.Float64,
            },
        ),
    )
    may_plan = enrich_event_lifecycle_columns(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 5, 11)],
                "available_date": [date(2026, 5, 12)],
                "cutoff_date": [None],
                "expiration_date": [date(2026, 11, 1)],
                "stage": ["预案"],
                "repurchased_shares": [None],
                "amount": [5e6],
                "max_price_limit": [20.0],
                "min_price_limit": [None],
            },
            schema_overrides={
                "cutoff_date": pl.Date,
                "repurchased_shares": pl.Float64,
                "min_price_limit": pl.Float64,
            },
        ),
    )
    writer.write_partition(
        "corp_repurchase_events", feb_plan, partition_key="all", merge_existing=True
    )
    writer.write_partition(
        "corp_repurchase_events", may_plan, partition_key="all", merge_existing=True
    )
    rep = reader.read_partition("corp_repurchase_events", "all").sort("ann_date")
    assert rep["event_key"].to_list() == ["1:repurchase:1", "1:repurchase:2"]

    # 3. Later earnings revision updates prior row's superseded_date on disk.
    v1 = enrich_event_lifecycle_columns(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "event_type": ["forecast"],
                "period_end_date": [date(2026, 6, 30)],
                "ann_date": [date(2026, 7, 1)],
                "available_date": [date(2026, 7, 2)],
                "update_flag": [0],
                "net_profit_yoy_min": [-0.5],
                "net_profit_yoy_max": [-0.3],
                "net_profit_min": [-1e7],
                "net_profit_max": [-5e6],
                "total_revenue": [None],
                "net_profit_parent": [None],
                "summary": ["首亏"],
            },
            schema_overrides={
                "total_revenue": pl.Float64,
                "net_profit_parent": pl.Float64,
            },
        ),
    )
    v2 = enrich_event_lifecycle_columns(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "event_type": ["forecast"],
                "period_end_date": [date(2026, 6, 30)],
                "ann_date": [date(2026, 7, 15)],
                "available_date": [date(2026, 7, 16)],
                "update_flag": [1],
                "net_profit_yoy_min": [0.2],
                "net_profit_yoy_max": [0.4],
                "net_profit_min": [2e7],
                "net_profit_max": [3e7],
                "total_revenue": [None],
                "net_profit_parent": [None],
                "summary": ["预增"],
            },
            schema_overrides={
                "total_revenue": pl.Float64,
                "net_profit_parent": pl.Float64,
            },
        ),
    )
    writer.write_partition(
        "fin_earnings_events", v1, partition_key="all", merge_existing=True
    )
    writer.write_partition(
        "fin_earnings_events", v2, partition_key="all", merge_existing=True
    )
    earn = reader.read_partition("fin_earnings_events", "all").sort("available_date")
    assert earn["superseded_date"].to_list() == [date(2026, 7, 16), OPEN_ENDED_SENTINEL]


@pytest.mark.unit
def test_scd2_fetchers_preserve_historical_name_and_emit_exit_transitions(
    tmp_path: Path,
) -> None:
    """Status fetcher preserves historical_name; margin fetcher emits False exits."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 5, d), date(2026, 5, d).weekday() < 5) for d in range(1, 31)],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="示例股份",
                asset_class="stock",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="000002.SZ",
                ticker="000002",
                name="正常股份",
                asset_class="stock",
                exchange="SZSE",
            ),
        ]
    )

    class _StatusMarginClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name == "namechange":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ", "000001.SZ"],
                        "name": ["*ST示例", "示例股份"],
                        "start_date": ["20240501", "20250501"],
                        "end_date": ["20250430", None],
                        "change_reason": ["ST", "摘帽"],
                    }
                )
            if api_name == "margin_secs":
                td = str(params.get("trade_date", ""))
                if td == "20260511":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ", "000002.SZ"],
                            "trade_date": [td, td],
                            "name": ["示例股份", "正常股份"],
                            "exchange": ["SZSE", "SZSE"],
                        }
                    )
                if td == "20260512":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000002.SZ"],
                            "trade_date": [td],
                            "name": ["正常股份"],
                            "exchange": ["SZSE"],
                        }
                    )
            return pl.DataFrame()

    status = fetch_ref_security_status_intervals(
        client=cast(TushareClient, _StatusMarginClient()),
        reference_store=ref_store,
    ).sort("effective_from")
    assert status["historical_name"].to_list() == ["*ST示例", "示例股份"]
    assert status["is_st"].to_list() == [True, False]
    assert status["status_reason"].to_list() == ["ST", "摘帽"]

    margin = fetch_ref_margin_eligibility_intervals(
        client=cast(TushareClient, _StatusMarginClient()),
        reference_store=ref_store,
        trade_dates=(date(2026, 5, 11), date(2026, 5, 12)),
    )
    inst1 = margin.filter(pl.col("instrument_id") == 1).sort("effective_from")
    assert inst1["is_margin_buy_eligible"].to_list() == [True, False]
    assert inst1["effective_from"].to_list() == [date(2026, 5, 12), date(2026, 5, 13)]
    assert inst1["effective_to"].to_list() == [date(2026, 5, 13), OPEN_ENDED_SENTINEL]


@pytest.mark.unit
@pytest.mark.pit
def test_us_macro_vintages_and_margin_intervals_prevent_pit_lookahead(
    tmp_path: Path,
) -> None:
    """available_date is strictly > max(obs_date, realtime_start) & > trade_date."""
    ref_store = ReferenceStore(tmp_path / "state")
    # Calendar ends on 2026-03-11 to trigger LookupError at upper bound.
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 3, d), date(2026, 3, d).weekday() < 5) for d in range(1, 12)],
    )
    us_raw = pl.DataFrame(
        {
            "indicator_code": ["US_CPI_YOY"],
            "series_id": ["CPIAUCSL"],
            "obs_date": [date(2026, 3, 10)],
            "realtime_start": [date(2026, 3, 1)],  # earlier than obs_date!
            "value": [310.5],
            "is_pit_revised": [True],
            "frequency": ["monthly"],
            "unit": ["index"],
        }
    )
    macro_df, _ = split_us_macro_and_rate_yields(us_raw, reference_store=ref_store)
    assert macro_df["available_date"][0] > date(2026, 3, 10)

    # Margin eligibility at calendar upper bound and with reference_store=None:
    edge_obs = pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [date(2026, 3, 11)],
            "is_margin_buy_eligible": [True],
            "is_short_sell_eligible": [True],
        }
    )
    at_end = build_margin_eligibility_intervals(edge_obs, reference_store=ref_store)
    assert at_end["available_date"][0] > date(2026, 3, 11)
    no_ref = build_margin_eligibility_intervals(edge_obs, reference_store=None)
    assert no_ref["available_date"][0] > date(2026, 3, 11)


@pytest.mark.unit
def test_seal_intervals_prunes_degenerate_rows_before_start_dedup() -> None:
    """Expired interval clamped to 2021-12-13 must not overwrite live interval."""
    frame = pl.DataFrame(
        {
            "taxonomy": ["sw_2021", "sw_2021"],
            "instrument_id": [1, 1],
            "l1_code": ["801010.SI", "801020.SI"],
            "raw_effective_from": [date(2018, 1, 1), date(2019, 6, 1)],
            "effective_to": [OPEN_ENDED_SENTINEL, date(2020, 1, 1)],
            "available_date": [date(2021, 12, 13), date(2021, 12, 13)],
        }
    )
    sealed = project_and_seal_intervals(
        frame, group_columns=("taxonomy", "instrument_id"), payload_columns=("l1_code",)
    )
    assert sealed.height == 1
    assert sealed["l1_code"][0] == "801010.SI"
    assert sealed["effective_from"][0] == date(2021, 12, 13)
    assert sealed["effective_to"][0] == OPEN_ENDED_SENTINEL


@pytest.mark.unit
@pytest.mark.pit
def test_etf_nav_aligned_masks_future_share_available_date(tmp_path: Path) -> None:
    """query_aligned masks both fund_shares & share_available_date when > spine date."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2025, 5, d), date(2025, 5, d).weekday() < 5) for d in range(1, 20)],
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2025, 5, 6)],
                "available_date": [date(2025, 5, 7)],
                "unit_nav": [1.05],
                "accum_nav": [1.10],
                "fund_shares": [1e7],
                "share_available_date": [date(2025, 5, 8)],
            }
        ),
        partition_key="2025",
    )
    query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    spine = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2025, 5, 7)]},
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    clock = QueryClock.post_close(date(2025, 5, 12))
    both = query.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=clock,
        columns=("unit_nav", "fund_shares", "share_available_date"),
    )
    assert both["unit_nav"][0] == pytest.approx(1.05)
    assert both["fund_shares"][0] is None
    assert both["share_available_date"][0] is None

    date_only = query.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=clock,
        columns=("unit_nav", "share_available_date"),
    )
    assert date_only["share_available_date"][0] is None


@pytest.mark.unit
def test_fetch_ref_industry_member_materializes_sw2014_sw2021_and_sw_pit(
    tmp_path: Path,
) -> None:
    """fetch_ref_industry_member fetches SW2014 + SW2021 & stitches sw_pit."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            )
        ]
    )

    class _SwClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name == "index_classify" and params.get("src") == "SW2014":
                return pl.DataFrame(
                    {
                        "index_code": ["801020.SI"],
                        "industry_name": ["采掘"],
                        "level": ["L1"],
                        "parent_code": [None],
                    },
                    schema_overrides={"parent_code": pl.String},
                )
            if api_name == "index_member" and params.get("is_new") == "Y":
                return pl.DataFrame(
                    {
                        "index_code": ["801020.SI"],
                        "con_code": ["000001.SZ"],
                        "in_date": ["20150101"],
                        "out_date": [None],
                        "is_new": ["Y"],
                    },
                    schema_overrides={"out_date": pl.String},
                )
            if api_name == "index_member_all" and params.get("is_new") == "Y":
                return pl.DataFrame(
                    {
                        "l1_code": ["801780.SI"],
                        "l1_name": ["银行"],
                        "ts_code": ["000001.SZ"],
                        "in_date": ["20100101"],
                        "out_date": [None],
                    },
                    schema_overrides={"out_date": pl.String},
                )
            return pl.DataFrame()

    intervals = fetch_ref_industry_member(
        client=cast(TushareClient, _SwClient()), reference_store=ref_store
    )
    assert set(intervals["taxonomy"].to_list()) == {"sw_2014", "sw_2021", "sw_pit"}
    pit = intervals.filter(pl.col("taxonomy") == "sw_pit").sort("effective_from")
    assert pit["l1_code"].to_list() == ["801020.SI", "801780.SI"]
    assert pit["effective_to"][0] == date(2021, 12, 13)
    assert pit["effective_from"][1] == date(2021, 12, 13)
    pit_sectors = {
        r.sector_code: r.sector_name
        for r in ref_store.list_taxonomy_sectors(taxonomy="sw_pit")
    }
    assert pit_sectors["801020.SI"] == "采掘"
    assert pit_sectors["801780.SI"] == "银行"


@pytest.mark.unit
def test_event_stage_is_non_null_on_earnings_and_insider_events() -> None:
    """Contracts & lifecycle enricher enforce non-null event_stage."""
    for key in ("fin_earnings_events", "corp_insider_trade_events"):
        stage_contract = next(
            c for c in LAKE_FIELD_CONTRACTS[key] if c.canonical_name == "event_stage"
        )
        assert stage_contract.nullable is False
        assert stage_contract.optional_on_write is False

    insider = enrich_event_lifecycle_columns(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 5, 11)],
                "holder_name": ["股东甲"],
                "trade_direction": ["decrease"],
                "begin_date": [date(2026, 5, 1)],
                "close_date": [date(2026, 5, 10)],
                "event_stage": [None],
            },
            schema_overrides={"event_stage": pl.String},
        ),
    )
    assert insider["event_stage"][0] == "actual"


@pytest.mark.unit
def test_security_status_stock_st_exit_and_empty_fallback(tmp_path: Path) -> None:
    """stock_st snapshots emit ST removal transitions; empty APIs fall back."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2015, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="000002.SZ",
                ticker="000002",
                name="*ST示例",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2015, 1, 1),
            ),
        ]
    )

    class _StockStClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name == "stock_st":
                td = str(params.get("trade_date", ""))
                if td == "20260511":
                    return pl.DataFrame(
                        {"ts_code": ["000001.SZ", "000002.SZ"], "trade_date": [td, td]}
                    )
                if td == "20260512":
                    return pl.DataFrame({"ts_code": ["000002.SZ"], "trade_date": [td]})
            return pl.DataFrame()

    st_out = fetch_ref_security_status_intervals(
        client=cast(TushareClient, _StockStClient()),
        reference_store=ref_store,
        trade_dates=(date(2026, 5, 11), date(2026, 5, 12)),
        existing_st_ids={1},
    )
    inst1 = st_out.filter(pl.col("instrument_id") == 1).sort("effective_from")
    assert inst1["is_st"].to_list() == [True, False]
    assert inst1["status_reason"].to_list() == ["stock_st", "st_removed"]

    class _EmptyClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = (api_name, fields, params)
            return pl.DataFrame()

    fb = fetch_ref_security_status_intervals(
        client=cast(TushareClient, _EmptyClient()),
        reference_store=ref_store,
        trade_dates=(date(2026, 5, 11),),
    ).sort("instrument_id")
    assert fb["historical_name"].to_list() == ["平安银行", "*ST示例"]
    assert fb["is_st"].to_list() == [False, True]


@pytest.mark.unit
def test_batch_refetch_helpers_and_runtime_interval_loaders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise batch adj refetchers, error fallbacks, and open interval loaders."""
    sample_df = pl.DataFrame({"trade_date": [date(2026, 5, 11)], "adj_factor": [1.0]})

    class _BatchOk:
        def __call__(self, ts_code: str) -> pl.DataFrame:
            _ = ts_code
            return sample_df

        def refetch_batch(self, codes: list[str]) -> dict[str, pl.DataFrame]:
            return dict.fromkeys(codes, sample_df)

    class _BatchBoom:
        def __call__(self, ts_code: str) -> pl.DataFrame:
            raise RuntimeError(f"http://user:pw@host/?token=secret {ts_code}")

        def refetch_batch(self, codes: list[str]) -> dict[str, pl.DataFrame]:
            _ = codes
            raise RuntimeError("http://user:pw@host/?token=secret")

    class _BatchNonMapping:
        def __call__(self, ts_code: str) -> pl.DataFrame:
            _ = ts_code
            return sample_df

        def refetch_batch(self, codes: list[str]) -> list[str]:
            return list(codes)

    ok_map = _run_batch_refetch(_BatchOk(), ["000001.SZ", "000002.SZ"])
    assert set(ok_map) == {"000001.SZ", "000002.SZ"}
    assert _fetch_single_refetch(_BatchOk(), "000001.SZ", ok_map) is sample_df
    assert _run_batch_refetch(_BatchBoom(), ["000001.SZ", "000002.SZ"]) == {}
    assert _fetch_single_refetch(_BatchBoom(), "000001.SZ", {}) is None
    assert _run_batch_refetch(_BatchNonMapping(), ["000001.SZ", "000002.SZ"]) == {}

    from contextlib import contextmanager

    @contextmanager
    def _fake_borrow(_settings: DataSourceSettings) -> Any:
        yield object()

    monkeypatch.setattr(lake_runtime_mod, "_borrow_tushare_client", _fake_borrow)
    bound_batch = _SettingsBoundRefetcher(DataSourceSettings(), lambda _c: _BatchOk())
    assert set(bound_batch.refetch_batch(["000001.SZ", "000002.SZ"])) == {
        "000001.SZ",
        "000002.SZ",
    }
    bound_single = _SettingsBoundRefetcher(
        DataSourceSettings(), lambda _c: lambda _code: sample_df
    )
    assert set(bound_single.refetch_batch(["000001.SZ"])) == {"000001.SZ"}

    # Open interval IDs & prior dominant contracts
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="IF",
                ticker="IF",
                name="IF Futures",
                asset_class="futures",
                exchange="CFFEX",
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)
    ctx_reader = lake_runtime_mod._make_ingestion_context(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=None,
        source_registry=None,
        lake_reader=reader,
    )
    assert (
        ctx_reader.load_open_interval_ids(
            "ref_security_status_intervals", flag_col="is_st"
        )
        == set()
    )
    writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "historical_name": ["*ST甲", "乙"],
                "is_st": [True, False],
                "status_reason": ["ST", None],
                "raw_effective_from": [date(2026, 5, 1), date(2026, 5, 1)],
                "effective_from": [date(2026, 5, 1), date(2026, 5, 1)],
                "effective_to": [OPEN_ENDED_SENTINEL, OPEN_ENDED_SENTINEL],
                "available_date": [date(2026, 5, 1), date(2026, 5, 1)],
            }
        ),
        partition_key="all",
    )
    assert ctx_reader.load_open_interval_ids(
        "ref_security_status_intervals", flag_col="is_st"
    ) == {1}

    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [10],
                "trade_date": [date(2026, 5, 10)],
                "dominant_contract": ["IF2606.CFX"],
                "futures_close": [4000.0],
                "futures_settle": [4000.0],
                "pre_settle": [3990.0],
                "spot_close": [4010.0],
                "basis": [-10.0],
                "basis_rate": [-0.0025],
                "annualized_basis_rate": [-0.03],
                "days_to_expiry": [30],
                "is_roll_day": [False],
                "volume": [1000.0],
                "open_interest": [5000.0],
            }
        ),
        partition_key="all",
    )
    assert _load_prior_dominant_contracts(
        reader, before_date=date(2026, 5, 11), reference_store=ref_store
    ) == {"IF": "IF2606.CFX"}
    assert (
        _load_prior_dominant_contracts(
            reader, before_date=date(2026, 5, 11), reference_store=None
        )
        == {}
    )


@pytest.mark.unit
def test_intervals_empty_and_validation_error_branches() -> None:
    """Exercise empty, null-column, missing-column, and degenerate interval branches."""
    empty_status = build_security_status_intervals(pl.DataFrame())
    assert empty_status.is_empty()
    assert "historical_name" in empty_status.columns

    empty_margin = build_margin_eligibility_intervals(pl.DataFrame())
    assert empty_margin.is_empty()

    empty_sw = build_sw_pit_industry_intervals(pl.DataFrame(), pl.DataFrame())
    assert empty_sw.is_empty()

    assert (
        validate_intervals_invariants(
            "ref_security_status_intervals",
            empty_status,
            group_columns=("instrument_id",),
        )
        == []
    )
    missing_err = validate_intervals_invariants(
        "ref_security_status_intervals",
        pl.DataFrame({"instrument_id": [1]}),
        group_columns=("instrument_id",),
    )
    assert any("missing required interval column" in e for e in missing_err)

    degen_err = validate_intervals_invariants(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "effective_from": [date(2026, 5, 10)],
                "effective_to": [date(2026, 5, 10)],
                "available_date": [date(2026, 5, 10)],
            }
        ),
        group_columns=("instrument_id",),
    )
    assert any("degenerate interval" in e for e in degen_err)

    # Coalescing adjacent identical payload segments
    adj = project_and_seal_intervals(
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "is_st": [True, True],
                "raw_effective_from": [date(2026, 5, 1), date(2026, 5, 10)],
                "effective_to": [OPEN_ENDED_SENTINEL, OPEN_ENDED_SENTINEL],
                "available_date": [date(2026, 5, 1), date(2026, 5, 10)],
            }
        ),
        group_columns=("instrument_id",),
        payload_columns=("is_st",),
    )
    assert adj.height == 1
    assert adj["effective_from"][0] == date(2026, 5, 1)
    assert adj["effective_to"][0] == OPEN_ENDED_SENTINEL


@pytest.mark.unit
def test_cn_bond_rate_shaping_and_doctor_corrupt_parquet_detection(
    tmp_path: Path,
) -> None:
    """Exercise CN bond yield shaping edge cases and Doctor read/FK errors."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    assert shape_cn_bond_yield_to_rate_daily(
        pl.DataFrame(), reference_store=ref_store
    ).is_empty()
    assert shape_cn_bond_yield_to_rate_daily(
        pl.DataFrame({"foo": [1]}), reference_store=ref_store
    ).is_empty()
    assert shape_cn_bond_yield_to_rate_daily(
        pl.DataFrame({"indicator_code": ["CN_BOND_YIELD_10Y"], "value": [0.02]}),
        reference_store=ref_store,
    ).is_empty()
    shaped = shape_cn_bond_yield_to_rate_daily(
        pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y", "CN_BOND_YIELD_10Y"],
                "obs_date": [date(2026, 5, 11), date(2026, 5, 12)],
                "value": ["0.0215", "."],
            }
        ),
        reference_store=ref_store,
    )
    assert shaped.height == 1
    assert shaped["yield_rate"][0] == pytest.approx(0.0215)

    # Corrupt parquet file on an _intervals dataset triggers read_error in Doctor
    bad_path = lake_root / "ref" / "security_status_intervals.parquet"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_bytes(b"not-a-parquet-file")
    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root),
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    checks = {c.name: c for c in doctor.run().checks}
    assert checks["intervals_invariants"].status == "fail"
    assert checks["reference_instrument_fk"].status == "fail"
