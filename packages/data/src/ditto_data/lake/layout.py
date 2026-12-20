"""
Canonical Tier 1 Parquet Golden Lake layout (18 dataset families, 26 physical paths).

Enforces explicit root paths, year-partitioned vs single-file layout, Zstd
level 3 compression, row-group sizing, and wave/visibility metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "LAKE_DATASET_SPECS",
    "LAKE_PARQUET_COMPRESSION",
    "LAKE_PARQUET_COMPRESSION_LEVEL",
    "LAKE_PARQUET_ROW_GROUP_SIZE",
    "LakeDatasetSpec",
    "VisibilityRule",
    "WaveName",
    "get_lake_dataset_spec",
    "list_lake_families",
    "validate_lake_root",
]

LAKE_PARQUET_COMPRESSION: Final[Literal["zstd"]] = "zstd"
LAKE_PARQUET_COMPRESSION_LEVEL: Final[int] = 3
LAKE_PARQUET_ROW_GROUP_SIZE: Final[int] = 131_072

type WaveName = Literal["wave1", "wave2", "wave3", "wave4", "weekly", "monthly"]
type VisibilityRule = Literal[
    "post_close_trade_date",
    "next_pre_open_trade_date",
    "etf_daily_composite",
    "pledge_margin_composite",
    "financial_ann_date",
    "event_ann_date",
    "index_daily_market",
    "index_weights_next_pre_open",
    "industry_half_open",
    "us_fred_alfred",
    "cn_macro_empirical_lag",
]


_YEAR_PARTITION_LEN: Final[int] = 4


@dataclass(frozen=True, slots=True)
class LakeDatasetSpec:
    """Metadata and physical storage contract for one Tier 1 Parquet dataset."""

    dataset_key: str
    family: str
    relative_template: str
    partitioned_by_year: bool
    date_column: str
    sort_columns: tuple[str, ...]
    primary_key_columns: tuple[str, ...]
    wave: WaveName
    visibility_rule: VisibilityRule
    high_cardinality_daily: bool = False
    quarantine_column: str | None = None
    auxiliary_permission_degradable: bool = False
    available_from: date | None = None

    def partition_path(self, lake_root: Path, partition_key: str = "all") -> Path:
        """Resolve absolute physical Parquet path for ``partition_key``."""
        if self.partitioned_by_year:
            if not partition_key.isdigit() or len(partition_key) != _YEAR_PARTITION_LEN:
                msg = (
                    f"Dataset {self.dataset_key!r} is year-partitioned; "
                    + f"expected 4-digit year partition_key, got {partition_key!r}"
                )
                raise ValueError(msg)
            return lake_root / self.relative_template.format(year=partition_key)
        return lake_root / self.relative_template

    def dataset_dir(self, lake_root: Path) -> Path:
        """Return directory containing this dataset's Parquet file(s)."""
        if self.partitioned_by_year:
            return (lake_root / self.relative_template.format(year="0000")).parent
        return (lake_root / self.relative_template).parent


# 18 dataset families, 26 physical paths under data/lake/
_SPECS: Final[tuple[LakeDatasetSpec, ...]] = (
    # --- Equity (7 physical paths, 6 families) ---
    LakeDatasetSpec(
        dataset_key="equity_daily",
        family="equity_daily",
        relative_template="equity/daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        quarantine_column="adj_status",
    ),
    LakeDatasetSpec(
        dataset_key="equity_daily_basic",
        family="equity_daily_basic",
        relative_template="equity/daily_basic/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
    ),
    LakeDatasetSpec(
        dataset_key="equity_moneyflow",
        family="equity_moneyflow",
        relative_template="equity/moneyflow/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date", "source_caliber"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        auxiliary_permission_degradable=True,
        available_from=date(2010, 1, 4),
    ),
    LakeDatasetSpec(
        dataset_key="equity_cyq_perf",
        family="equity_cyq_perf",
        relative_template="equity/cyq_perf/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        auxiliary_permission_degradable=True,
        available_from=date(2018, 1, 2),
    ),
    LakeDatasetSpec(
        dataset_key="equity_financial_raw",
        family="equity_financial",
        relative_template="equity/financial_raw/{year}.parquet",
        partitioned_by_year=True,
        date_column="f_ann_date",
        sort_columns=(
            "instrument_id",
            "f_ann_date",
            "end_date",
            "statement_type",
            "report_type",
        ),
        primary_key_columns=(
            "instrument_id",
            "end_date",
            "f_ann_date",
            "statement_type",
            "report_type",
        ),
        wave="wave2",
        visibility_rule="financial_ann_date",
    ),
    LakeDatasetSpec(
        dataset_key="equity_financial_ttm",
        family="equity_financial",
        relative_template="equity/financial_ttm.parquet",
        partitioned_by_year=False,
        date_column="available_date",
        sort_columns=("instrument_id", "available_date", "end_date"),
        primary_key_columns=("instrument_id", "end_date", "f_ann_date"),
        wave="wave2",
        visibility_rule="financial_ann_date",
    ),
    LakeDatasetSpec(
        dataset_key="equity_earnings_events",
        family="equity_earnings_events",
        relative_template="equity/earnings_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=(
            "ann_date",
            "instrument_id",
            "event_type",
            "end_date",
            "update_flag",
        ),
        primary_key_columns=(
            "instrument_id",
            "event_type",
            "end_date",
            "ann_date",
            "update_flag",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    # --- Smart Money & Corporate Events (8 physical paths, 4 families) ---
    LakeDatasetSpec(
        dataset_key="smart_limit_list",
        family="smart_limit_and_top",
        relative_template="smart_money_events/limit_list/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date", "limit_type"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=False,
        available_from=date(2020, 1, 2),
    ),
    LakeDatasetSpec(
        dataset_key="smart_top_list_inst",
        family="smart_limit_and_top",
        relative_template="smart_money_events/top_list_inst/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "trade_date",
            "side",
            "exalter",
            "reason",
        ),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2005, 1, 4),
    ),
    LakeDatasetSpec(
        dataset_key="smart_industry_flow",
        family="smart_industry_flow",
        relative_template="smart_money_events/industry_flow/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "ts_code"),
        primary_key_columns=("ts_code", "trade_date"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2024, 9, 11),
    ),
    LakeDatasetSpec(
        dataset_key="smart_pledge_margin",
        family="smart_pledge_margin",
        relative_template="smart_money_events/pledge_margin/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date", "record_type"),
        wave="wave4",
        visibility_rule="pledge_margin_composite",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 3, 31),
    ),
    LakeDatasetSpec(
        dataset_key="smart_share_float",
        family="smart_corporate_events",
        relative_template="smart_money_events/share_float.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "float_date",
            "holder_name",
            "share_type",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    LakeDatasetSpec(
        dataset_key="smart_repurchase",
        family="smart_corporate_events",
        relative_template="smart_money_events/repurchase.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "proc",
            "end_date",
            "exp_date",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    LakeDatasetSpec(
        dataset_key="smart_holder_number",
        family="smart_corporate_events",
        relative_template="smart_money_events/holder_number.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=("instrument_id", "end_date", "ann_date"),
        wave="weekly",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    LakeDatasetSpec(
        dataset_key="smart_holder_trade",
        family="smart_corporate_events",
        relative_template="smart_money_events/holder_trade.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "holder_name",
            "in_de",
            "begin_date",
            "close_date",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    # --- ETF (2 physical paths, 1 family) ---
    LakeDatasetSpec(
        dataset_key="etf_daily",
        family="etf",
        relative_template="etf/daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="etf_daily_composite",
        high_cardinality_daily=True,
        quarantine_column="adj_status",
    ),
    LakeDatasetSpec(
        dataset_key="etf_dividend",
        family="etf",
        relative_template="etf/dividend.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=("instrument_id", "ann_date", "ex_date", "div_proc"),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    # --- Index & Futures Basis (4 physical paths, 3 families) ---
    LakeDatasetSpec(
        dataset_key="index_daily",
        family="index_daily",
        relative_template="index/daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "index_code"),
        primary_key_columns=("index_code", "trade_date"),
        wave="wave1",
        visibility_rule="index_daily_market",
    ),
    LakeDatasetSpec(
        dataset_key="index_weights",
        family="index_weights",
        relative_template="index/weights/{year}.parquet",
        partitioned_by_year=True,
        date_column="obs_date",
        sort_columns=("obs_date", "index_code", "instrument_id"),
        primary_key_columns=("index_code", "instrument_id", "obs_date"),
        wave="monthly",
        visibility_rule="index_weights_next_pre_open",
        auxiliary_permission_degradable=True,
    ),
    LakeDatasetSpec(
        dataset_key="index_valuation",
        family="index_valuation_basis",
        relative_template="index/valuation/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "index_code"),
        primary_key_columns=("index_code", "trade_date"),
        wave="wave1",
        visibility_rule="next_pre_open_trade_date",
    ),
    LakeDatasetSpec(
        dataset_key="index_futures_basis",
        family="index_valuation_basis",
        relative_template="index/futures_basis.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("trade_date", "product"),
        primary_key_columns=("product", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 4, 16),
    ),
    # --- Macro (3 physical paths, 3 families) ---
    LakeDatasetSpec(
        dataset_key="macro_us_fred",
        family="macro_us_fred",
        relative_template="macro/us_fred.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "obs_date", "realtime_start"),
        primary_key_columns=("indicator_code", "obs_date", "realtime_start"),
        wave="wave4",
        visibility_rule="us_fred_alfred",
    ),
    LakeDatasetSpec(
        dataset_key="macro_cn_macro",
        family="macro_cn_macro",
        relative_template="macro/cn_macro.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "obs_date"),
        primary_key_columns=("indicator_code", "obs_date"),
        wave="wave1",
        visibility_rule="cn_macro_empirical_lag",
    ),
    LakeDatasetSpec(
        dataset_key="macro_fx_commodity",
        family="macro_fx_commodity",
        relative_template="macro/fx_commodity.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("trade_date", "symbol"),
        primary_key_columns=("symbol", "trade_date"),
        wave="wave4",
        visibility_rule="next_pre_open_trade_date",
        auxiliary_permission_degradable=True,
    ),
    # --- Reference (2 physical paths, 1 family) ---
    LakeDatasetSpec(
        dataset_key="ref_dividend",
        family="reference_corporate",
        relative_template="reference/dividend.parquet",
        partitioned_by_year=False,
        date_column="imp_ann_date",
        sort_columns=("imp_ann_date", "ex_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "imp_ann_date",
            "ex_date",
            "end_date",
            "base_date",
            "div_proc",
            "terms_hash",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
    ),
    LakeDatasetSpec(
        dataset_key="ref_industry_member",
        family="reference_corporate",
        relative_template="reference/industry_member.parquet",
        partitioned_by_year=False,
        date_column="effective_from",
        sort_columns=("instrument_id", "effective_from"),
        primary_key_columns=("instrument_id", "l3_code", "effective_from"),
        wave="monthly",
        visibility_rule="industry_half_open",
        auxiliary_permission_degradable=True,
    ),
)

LAKE_DATASET_SPECS: Final[dict[str, LakeDatasetSpec]] = {
    spec.dataset_key: spec for spec in _SPECS
}


def get_lake_dataset_spec(dataset_key: str) -> LakeDatasetSpec:
    """Resolve one registered Tier 1 dataset spec or fail closed."""
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if spec is None:
        msg = f"Unknown Tier 1 lake dataset_key: {dataset_key!r}"
        raise KeyError(msg)
    return spec


def list_lake_families() -> tuple[str, ...]:
    """Return sorted unique Tier 1 dataset family names."""
    return tuple(sorted({spec.family for spec in LAKE_DATASET_SPECS.values()}))


def validate_lake_root(lake_root: Path) -> Path:
    """Require an explicit absolute path for the Tier 1 Parquet lake root."""
    resolved = lake_root.expanduser()
    if not resolved.is_absolute():
        msg = f"Tier 1 lake_root must be an explicit absolute path, got {lake_root!r}"
        raise ValueError(msg)
    return resolved
