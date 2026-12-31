"""T1 tests for declarative LakeFieldContract registry and Parquet lineage metadata."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.contracts import (
    LAKE_FIELD_CONTRACTS,
    LakeFieldContract,
    build_parquet_lineage_metadata,
    get_lake_field_contracts,
    parse_parquet_lineage_metadata,
    validate_parquet_lineage_metadata,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS, empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_kernel import DittoError

EXPECTED_39_DATASETS: frozenset[str] = frozenset(
    {
        "eq_bar_daily",
        "eq_valuation_daily",
        "eq_moneyflow_daily",
        "eq_chip_distribution_daily",
        "eq_limit_hit_daily",
        "eq_dragon_tiger_seat_daily",
        "eq_margin_daily",
        "fin_statement_vintages",
        "fin_metric_vintages",
        "fin_earnings_events",
        "corp_dividend_events",
        "corp_repurchase_events",
        "corp_share_unlock_events",
        "corp_insider_trade_events",
        "corp_holder_count_events",
        "corp_equity_pledge_weekly",
        "etf_bar_daily",
        "etf_nav_daily",
        "etf_dividend_events",
        "cb_bar_daily",
        "idx_bar_daily",
        "idx_global_bar_daily",
        "idx_valuation_daily",
        "idx_constituent_weight_monthly",
        "idx_sector_moneyflow_daily",
        "fut_cn_bar_daily",
        "fut_global_bar_daily",
        "fut_index_basis_daily",
        "crypto_bar_daily",
        "fx_bar_daily",
        "commodity_spot_bar_daily",
        "rate_cn_yield_daily",
        "rate_exchange_repo_daily",
        "rate_us_yield_daily",
        "ref_industry_intervals",
        "ref_security_status_intervals",
        "ref_margin_eligibility_intervals",
        "macro_us_indicator_vintages",
        "macro_cn_indicator_vintages",
    }
)

FORBIDDEN_LEGACY_COLUMNS: frozenset[str] = frozenset(
    {
        "ts_code",
        "pct_change",
        "limit_pct",
        "rzye",
        "rzmre",
        "rzche",
        "rqye",
        "rqmcl",
        "rqyl",
        "rzrqye",
        "unrest_pledge",
        "rest_pledge",
        "fd_amount",
        "exalter",
        "c_pay_acq_const_fiolta",
        "total_hldr_eqy_exc_min_int",
        "profit_dedt_q",
        "profit_dedt_ttm",
        "profit_dedt_yoy_q",
        "imp_anndate",
        "fund_adj",
        "fund_share",
        "cost_5pct",
        "cost_15pct",
        "cost_50pct",
        "cost_85pct",
        "cost_95pct",
        "weight_avg",
        "his_low",
        "his_high",
        "in_de",
        "holder_num",
        "company_num",
        "need_pit",
        "end_date",
        "f_ann_date",
        "n_income",
        "oper_cost",
        "operate_profit",
        "total_liab",
        "n_cashflow_act",
        "rd_exp",
        "comp_type",
        "end_type",
        "total_mv",
        "circ_mv",
        "float_mv",
        "free_share",
        "turnover_rate_f",
        "dv_ratio",
        "dv_ttm",
        "ocfps",
        "p_change_min",
        "p_change_max",
        "last_parent_net",
        "div_proc",
        "cash_div_tax",
        "stk_div",
        "stk_bo_rate",
        "stk_co_rate",
        "base_share",
        "proc",
        "vol",
        "exp_date",
        "high_limit",
        "low_limit",
        "float_date",
        "float_share",
        "float_ratio",
        "cur_stage",
        "change_vol",
        "after_share",
        "after_ratio",
        "total_share",
        "div_cash",
        "earpay_date",
        "ear_distr",
        "ear_amount",
        "first_time",
        "last_time",
        "up_stat",
        "limit_amount",
        "record_type",
    }
)


def test_all_39_canonical_datasets_registered_with_complete_field_contracts() -> None:
    assert set(LAKE_DATASET_SPECS) == EXPECTED_39_DATASETS
    assert set(LAKE_FIELD_CONTRACTS) == EXPECTED_39_DATASETS
    assert set(LAKE_SCHEMAS) == EXPECTED_39_DATASETS
    assert len(LAKE_DATASET_SPECS) == 39

    for dataset_key, spec in LAKE_DATASET_SPECS.items():
        assert not dataset_key.endswith(("_pit", "_ttm"))
        assert "cross" not in dataset_key
        assert spec.visibility_rule not in {
            "pledge_margin_composite",
            "etf_daily_composite",
            "index_daily_market",
        }
        assert spec.criticality_tier in {"C0", "C1", "C2", "C3"}
        assert spec.authority_tier in {
            "statutory_exchange",
            "audited_filing",
            "official_macro",
            "vendor_modeled",
            "derived_internal",
        }
        contracts = get_lake_field_contracts(dataset_key)
        assert len(contracts) == len(LAKE_SCHEMAS[dataset_key])
        contract_names = [c.canonical_name for c in contracts]
        assert "ticker" not in contract_names, f"{dataset_key} must not carry ticker"
        assert "source" not in contract_names, f"{dataset_key} must not carry source"
        assert len(contract_names) == len(set(contract_names))
        assert contract_names == list(LAKE_SCHEMAS[dataset_key].keys())
        for pk in spec.primary_key_columns:
            assert pk in contract_names, f"{dataset_key} PK {pk!r} missing from schema"
        assert spec.date_column in contract_names


def test_zero_aip140_or_legacy_naming_violations_across_27_tables() -> None:
    for dataset_key, contracts in LAKE_FIELD_CONTRACTS.items():
        for c in contracts:
            assert isinstance(c, LakeFieldContract)
            assert c.canonical_name not in FORBIDDEN_LEGACY_COLUMNS, (
                f"{dataset_key}.{c.canonical_name} uses forbidden legacy name"
            )
            assert not c.canonical_name.endswith("_pct"), (
                f"{dataset_key}.{c.canonical_name} violates AIP-140 (_pct suffix)"
            )
            assert c.vendor_endpoint.strip() != ""
            assert c.vendor_field.strip() != ""
            assert c.vendor_scale > 0.0


def test_eq_and_etf_bars_share_isomorphic_core_columns() -> None:
    eq_cols = set(LAKE_SCHEMAS["eq_bar_daily"])
    etf_cols = set(LAKE_SCHEMAS["etf_bar_daily"])
    shared_required = {
        "instrument_id",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "amount",
        "adj_factor",
        "adj_status",
        "up_limit",
        "down_limit",
        "limit_rule",
        "limit_source",
    }
    assert shared_required <= eq_cols
    assert shared_required <= etf_cols


def test_parquet_writer_stamps_lineage_metadata_for_all_39_tables(
    tmp_path: Path,
) -> None:
    lake_root = tmp_path / "lake"
    store = LakeCatalogStore(tmp_path)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    for dataset_key, spec in LAKE_DATASET_SPECS.items():
        part_key = "2026" if spec.partitioned_by_year else "all"
        receipt = writer.write_partition(
            dataset_key,
            empty_lake_frame(dataset_key),
            partition_key=part_key,
        )
        raw_meta = pl.read_parquet_metadata(receipt.path)
        assert validate_parquet_lineage_metadata(dataset_key, raw_meta) == []
        parsed = parse_parquet_lineage_metadata(raw_meta)
        assert set(parsed) == set(LAKE_SCHEMAS[dataset_key])
        for info in parsed.values():
            assert info["vendor_endpoint"]
            assert info["vendor_field"]
            assert info["dimension"]
            assert float(str(info["vendor_scale"])) > 0.0

    expected_hashes = {
        dk: store.latest_partition_checksums(dk) for dk in LAKE_DATASET_SPECS
    }
    insp = reader.inspect_lake_files(expected_hashes)
    assert insp.checked_files == 39
    assert insp.schema_errors == ()
    assert insp.checksum_errors == ()


def test_validate_parquet_lineage_metadata_detects_missing_or_mismatched() -> None:
    assert validate_parquet_lineage_metadata("eq_bar_daily", None)
    assert validate_parquet_lineage_metadata("eq_bar_daily", {})
    wrong_meta = build_parquet_lineage_metadata("etf_bar_daily")
    errs = validate_parquet_lineage_metadata("eq_bar_daily", wrong_meta)
    assert any("dataset_key" in err for err in errs)
    bad_ver = dict(build_parquet_lineage_metadata("eq_bar_daily"))
    bad_ver["ditto.schema_version"] = "legacy-0"
    ver_errs = validate_parquet_lineage_metadata("eq_bar_daily", bad_ver)
    assert any("schema_version" in err for err in ver_errs)


def test_inspect_lake_files_detects_column_dtype_mismatch(tmp_path: Path) -> None:
    lake_root = tmp_path / "lake"
    spec = LAKE_DATASET_SPECS["corp_holder_count_events"]
    target = spec.partition_path(lake_root, "all")
    target.parent.mkdir(parents=True, exist_ok=True)
    bad_df = empty_lake_frame("corp_holder_count_events").with_columns(
        pl.col("holder_count").cast(pl.Float64)
    )
    bad_df.write_parquet(
        target,
        metadata=build_parquet_lineage_metadata("corp_holder_count_events"),
    )
    insp = LakePartitionReader(lake_root).inspect_lake_files()
    assert any("dtype mismatch" in err for err in insp.schema_errors)


def test_eq_margin_daily_non_null_sla_catches_corruption_and_allows_margin_secs() -> (
    None
):
    from datetime import date

    from ditto_data.quality.lake_dq_gate import evaluate_non_null_slas

    d = date(2026, 3, 10)
    # 1 valid margin row + 100 corrupted non-eligible NULL rows MUST fail SLA
    corrupted = pl.DataFrame(
        {
            "instrument_id": list(range(1, 102)),
            "trade_date": [d] * 101,
            "margin_buy_balance": [1e8] + [None] * 100,
            "margin_buy_amount": [1e7] + [None] * 100,
            "short_sell_balance": [1e6] + [None] * 100,
            "total_margin_short_balance": [1.01e8] + [None] * 100,
            "is_margin_eligible": [True] + [None] * 100,
        }
    )
    breaches = evaluate_non_null_slas("eq_margin_daily", corrupted)
    assert any(b.column == "margin_buy_balance" for b in breaches)

    # Pure margin_secs eligibility rows (is_margin_eligible=True, NULL balances) pass
    margin_secs_only = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [d, d],
            "margin_buy_balance": [None, None],
            "margin_buy_amount": [None, None],
            "short_sell_balance": [None, None],
            "total_margin_short_balance": [None, None],
            "is_margin_eligible": [True, True],
        }
    )
    assert evaluate_non_null_slas("eq_margin_daily", margin_secs_only) == []


def test_old_unlock_units_cannot_be_quoted_or_relabelled_by_incremental_writes(
    tmp_path: Path,
) -> None:
    dataset = "corp_share_unlock_events"
    root = tmp_path / "lake"
    store = LakeCatalogStore(tmp_path)
    writer = LakePartitionWriter(lake_root=root, catalog_store=store)
    reader = LakePartitionReader(root)
    day = date(2026, 12, 18)
    row = pl.DataFrame(
        {
            "instrument_id": [1],
            "unlock_date": [day],
            "ann_date": [date(2026, 12, 16)],
            "available_date": [date(2026, 12, 17)],
            "superseded_date": [date.max],
            "event_key": ["holder"],
            "is_cancelled": [False],
            "share_type": ["首发"],
            "holder_name": ["甲"],
            "unlock_shares": [500_000.0],
            "unlock_share_ratio": [0.025],
        }
    )
    metadata = build_parquet_lineage_metadata(dataset)
    contracts = parse_parquet_lineage_metadata(metadata)
    contracts["unlock_shares"]["vendor_scale"] = 10_000
    metadata["ditto.field_contracts"] = json.dumps(contracts)
    path = LAKE_DATASET_SPECS[dataset].partition_path(root, "all")
    path.parent.mkdir(parents=True, exist_ok=True)
    row.write_parquet(path, metadata=metadata)
    before = path.read_bytes()
    for frame in (
        reader.read_partition(dataset),
        reader.scan_dataset(dataset).collect(),
    ):
        assert frame.item(0, "unlock_shares") is None
        assert frame.item(0, "unlock_share_ratio") is None
        assert frame.item(0, "unlock_date") == day
    # A ratio-only consumer must not inherit an unresolved lot's 5% signal.
    cols = ["unlock_share_ratio"]
    assert reader.read_partition(dataset, columns=cols).rows() == [(None,)]
    assert reader.scan_dataset(dataset, columns=cols).collect().rows() == [(None,)]
    assert reader.read_partition(dataset, columns=["holder_name"]).rows() == [("甲",)]
    assert reader.inspect_lake_files().schema_errors
    corrected = row.with_columns(pl.lit(50.0).alias("unlock_shares"))
    with pytest.raises(DittoError, match="unlock_shares"):
        writer.write_partition(dataset, corrected, merge_existing=True)
    assert path.read_bytes() == before
    assert store.latest_partition_checksums(dataset) == {}
    writer.write_partition(dataset, corrected)
    writer.write_partition(dataset, corrected, merge_existing=True)
    assert reader.read_partition(dataset).item(0, "unlock_shares") == 50
    assert reader.read_partition(dataset, columns=cols).item() == 0.025
    assert reader.scan_dataset(dataset, columns=cols).collect().item() == 0.025
    assert not reader.inspect_lake_files().schema_errors

    # A restore can replace a path between planning a lazy scan and collection.
    planned = reader.scan_dataset(dataset, columns=["unlock_shares"])
    restored = path.with_suffix(".restored")
    restored.write_bytes(before)
    restored.replace(path)
    assert planned.collect().item() == 50
    assert (
        reader.scan_dataset(dataset, columns=["unlock_shares"]).collect().item() is None
    )
