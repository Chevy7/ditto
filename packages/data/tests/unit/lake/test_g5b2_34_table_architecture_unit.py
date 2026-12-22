"""Dedicated G5B-2 tests for the 34-table orthogonal Lake v2 architecture."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.fetchers.equities import build_equity_adj_refetcher
from ditto_data.ingestion.fetchers.etfs import _fetch_fund_rows_by_code
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.contracts import LAKE_FIELD_CONTRACTS
from ditto_data.lake.intervals import (
    OPEN_ENDED_SENTINEL,
    build_sw_pit_industry_intervals,
    validate_intervals_invariants,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.price_limits import (
    derive_etf_limit_flags,
    derive_stock_limit_flags,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


@pytest.mark.unit
def test_g5b2_34_table_registry_naming_columns_and_governance_metadata() -> None:
    """Exit criterion 1: 34 orthogonal tables, zero forbidden cols, full metadata."""
    assert len(LAKE_DATASET_SPECS) == 34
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
                ts_code="000001.SZ",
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
    # 7 core checks without backup_service (8 when backup_service is attached).
    assert len(healthy.checks) == 7
    check_map = {c.name: c for c in healthy.checks}
    assert {
        "sqlite_integrity",
        "sqlite_size_budget",
        "parquet_golden_lake",
        "watermarks_and_dq",
        "non_null_sla",
        "intervals_invariants",
        "reference_instrument_fk",
    } == set(check_map)
    assert check_map["intervals_invariants"].status == "pass"
    assert check_map["reference_instrument_fk"].status == "pass"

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
