"""
Canonical Tier 1 Parquet Golden Lake layout (27 ``<domain>_<entity>_<grain>`` tables).

Enforces explicit root paths, year-partitioned vs single-file layout, Zstd
level 3 compression, row-group sizing, and wave/visibility metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "LAKE_DATASET_SPECS",
    "LAKE_PARQUET_COMPRESSION",
    "LAKE_PARQUET_COMPRESSION_LEVEL",
    "LAKE_PARQUET_DATA_PAGE_SIZE",
    "LAKE_PARQUET_ROW_GROUP_SIZE",
    "LAKE_PARQUET_STATISTICS",
    "AlignmentMode",
    "AvailabilityPhase",
    "LakeDatasetSpec",
    "TemporalTopology",
    "VisibilityRule",
    "WaveName",
    "get_lake_dataset_spec",
    "list_lake_families",
    "validate_lake_root",
]

LAKE_PARQUET_COMPRESSION: Final[Literal["zstd"]] = "zstd"
LAKE_PARQUET_COMPRESSION_LEVEL: Final[int] = 3
LAKE_PARQUET_ROW_GROUP_SIZE: Final[int] = 131_072
LAKE_PARQUET_DATA_PAGE_SIZE: Final[int] = 65_536
LAKE_PARQUET_STATISTICS: Final[Literal["full"]] = "full"

type WaveName = Literal["wave1", "wave2", "wave3", "wave4", "weekly", "monthly"]
type TemporalTopology = Literal["grid", "vintages", "events", "intervals"]
type AvailabilityPhase = Literal["POST_CLOSE", "NEXT_PRE_OPEN"]
type AlignmentMode = Literal[
    "same_calendar_equi",
    "bounded_asof",
    "vintages",
    "vintages_macro",
    "events",
    "intervals",
]
type VisibilityRule = Literal[
    "post_close_trade_date",
    "next_pre_open_trade_date",
    "etf_daily_composite",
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
    topology: TemporalTopology = "grid"
    availability_phase: AvailabilityPhase = "POST_CLOSE"
    alignment_mode: AlignmentMode = "same_calendar_equi"
    max_staleness: timedelta | None = None
    entity_columns: tuple[str, ...] = ("instrument_id",)
    required_partition_columns: tuple[str, ...] = ()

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


# 27 canonical <domain>_<entity>_<grain> Tier 1 Parquet tables under data/lake/
_SPECS: Final[tuple[LakeDatasetSpec, ...]] = (
    # --- Equity (7 physical paths) ---
    LakeDatasetSpec(
        dataset_key="eq_bars_daily",
        family="eq_bars",
        relative_template="eq/bars_daily/{year}.parquet",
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
        dataset_key="eq_valuation_daily",
        family="eq_valuation",
        relative_template="eq/valuation_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
    ),
    LakeDatasetSpec(
        dataset_key="eq_moneyflow_daily",
        family="eq_moneyflow",
        relative_template="eq/moneyflow_daily/{year}.parquet",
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
        dataset_key="eq_chip_dist_daily",
        family="eq_chip_dist",
        relative_template="eq/chip_dist_daily/{year}.parquet",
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
        dataset_key="eq_limit_hit_daily",
        family="eq_limit_and_top",
        relative_template="eq/limit_hit_daily/{year}.parquet",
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
        dataset_key="eq_dragon_tiger_inst_daily",
        family="eq_limit_and_top",
        relative_template="eq/dragon_tiger_inst_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "trade_date",
            "side",
            "seat_name",
            "reason",
        ),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2005, 1, 4),
    ),
    LakeDatasetSpec(
        dataset_key="eq_margin_daily",
        family="eq_margin",
        relative_template="eq/margin_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="next_pre_open_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 3, 31),
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="same_calendar_equi",
    ),
    # --- Financial Statements & Earnings (3 physical paths) ---
    LakeDatasetSpec(
        dataset_key="fin_statements_pit",
        family="fin_statements",
        relative_template="fin/statements_pit/{year}.parquet",
        partitioned_by_year=True,
        date_column="first_ann_date",
        sort_columns=(
            "instrument_id",
            "first_ann_date",
            "period_end_date",
            "statement_type",
            "report_type",
        ),
        primary_key_columns=(
            "instrument_id",
            "period_end_date",
            "first_ann_date",
            "statement_type",
            "report_type",
        ),
        wave="wave2",
        visibility_rule="financial_ann_date",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages",
    ),
    LakeDatasetSpec(
        dataset_key="fin_metrics_ttm",
        family="fin_statements",
        relative_template="fin/metrics_ttm.parquet",
        partitioned_by_year=False,
        date_column="available_date",
        sort_columns=("instrument_id", "available_date", "period_end_date"),
        primary_key_columns=("instrument_id", "period_end_date", "first_ann_date"),
        wave="wave2",
        visibility_rule="financial_ann_date",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages",
    ),
    LakeDatasetSpec(
        dataset_key="fin_earnings_events",
        family="fin_earnings",
        relative_template="fin/earnings_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=(
            "ann_date",
            "instrument_id",
            "event_type",
            "period_end_date",
            "update_flag",
        ),
        primary_key_columns=(
            "instrument_id",
            "event_type",
            "period_end_date",
            "ann_date",
            "update_flag",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    # --- Corporate Actions & Shareholder Events (6 physical paths) ---
    LakeDatasetSpec(
        dataset_key="corp_dividend_events",
        family="corp_events",
        relative_template="corp/dividend_events.parquet",
        partitioned_by_year=False,
        date_column="imp_ann_date",
        sort_columns=("imp_ann_date", "ex_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "imp_ann_date",
            "ex_date",
            "period_end_date",
            "base_date",
            "stage",
            "terms_hash",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    LakeDatasetSpec(
        dataset_key="corp_repurchase_events",
        family="corp_events",
        relative_template="corp/repurchase_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "stage",
            "cutoff_date",
            "expiration_date",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    LakeDatasetSpec(
        dataset_key="corp_share_unlock_events",
        family="corp_events",
        relative_template="corp/share_unlock_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "unlock_date",
            "holder_name",
            "share_type",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    LakeDatasetSpec(
        dataset_key="corp_insider_trade_events",
        family="corp_events",
        relative_template="corp/insider_trade_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "holder_name",
            "trade_direction",
            "begin_date",
            "close_date",
        ),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    LakeDatasetSpec(
        dataset_key="corp_holder_count_events",
        family="corp_events",
        relative_template="corp/holder_count_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=("instrument_id", "record_date", "ann_date"),
        wave="weekly",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    LakeDatasetSpec(
        dataset_key="corp_equity_pledge_weekly",
        family="corp_pledge",
        relative_template="corp/equity_pledge_weekly/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="weekly",
        visibility_rule="next_pre_open_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2014, 3, 7),
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=21),
    ),
    # --- ETF (2 physical paths) ---
    LakeDatasetSpec(
        dataset_key="etf_bars_nav_daily",
        family="etf",
        relative_template="etf/bars_nav_daily/{year}.parquet",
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
        dataset_key="etf_dividend_events",
        family="etf",
        relative_template="etf/dividend_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("ann_date", "instrument_id"),
        primary_key_columns=("instrument_id", "ann_date", "ex_date", "stage"),
        wave="wave2",
        visibility_rule="event_ann_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
    ),
    # --- Index & Sector Flow (4 physical paths) ---
    LakeDatasetSpec(
        dataset_key="idx_bars_daily",
        family="idx_bars",
        relative_template="idx/bars_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "index_code"),
        primary_key_columns=("index_code", "trade_date"),
        wave="wave1",
        visibility_rule="index_daily_market",
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        max_staleness=timedelta(days=15),
        entity_columns=("index_code",),
    ),
    LakeDatasetSpec(
        dataset_key="idx_valuation_daily",
        family="idx_valuation",
        relative_template="idx/valuation_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "index_code"),
        primary_key_columns=("index_code", "trade_date"),
        wave="wave1",
        visibility_rule="next_pre_open_trade_date",
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="same_calendar_equi",
        entity_columns=("index_code",),
    ),
    LakeDatasetSpec(
        dataset_key="idx_constituent_weights_monthly",
        family="idx_weights",
        relative_template="idx/constituent_weights_monthly/{year}.parquet",
        partitioned_by_year=True,
        date_column="obs_date",
        sort_columns=("obs_date", "index_code", "instrument_id"),
        primary_key_columns=("index_code", "instrument_id", "obs_date"),
        wave="monthly",
        visibility_rule="index_weights_next_pre_open",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=45),
        entity_columns=("instrument_id",),
        required_partition_columns=("index_code",),
    ),
    LakeDatasetSpec(
        dataset_key="idx_ths_sector_moneyflow_daily",
        family="idx_sector_flow",
        relative_template="idx/ths_sector_moneyflow_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "sector_code"),
        primary_key_columns=("sector_code", "trade_date"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2024, 9, 11),
        entity_columns=("sector_code",),
    ),
    # --- Futures (1 physical path) ---
    LakeDatasetSpec(
        dataset_key="fut_index_basis_daily",
        family="fut_basis",
        relative_template="fut/index_basis_daily.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("trade_date", "product"),
        primary_key_columns=("product", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 4, 16),
        entity_columns=("product",),
    ),
    # --- Reference (1 physical path) ---
    LakeDatasetSpec(
        dataset_key="ref_industry_membership_intervals",
        family="ref_industry",
        relative_template="ref/industry_membership_intervals.parquet",
        partitioned_by_year=False,
        date_column="effective_from",
        sort_columns=("instrument_id", "effective_from"),
        primary_key_columns=("instrument_id", "l3_code", "effective_from"),
        wave="monthly",
        visibility_rule="industry_half_open",
        auxiliary_permission_degradable=True,
        topology="intervals",
        availability_phase="POST_CLOSE",
        alignment_mode="intervals",
    ),
    # --- Macro & Cross-Market (3 physical paths) ---
    LakeDatasetSpec(
        dataset_key="macro_us_indicators_pit",
        family="macro_us",
        relative_template="macro/us_indicators_pit.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "obs_date", "realtime_start"),
        primary_key_columns=("indicator_code", "obs_date", "realtime_start"),
        wave="wave4",
        visibility_rule="us_fred_alfred",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages_macro",
        max_staleness=timedelta(days=45),
        entity_columns=(),
    ),
    LakeDatasetSpec(
        dataset_key="macro_cn_indicators_pit",
        family="macro_cn",
        relative_template="macro/cn_indicators_pit.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "obs_date"),
        primary_key_columns=("indicator_code", "obs_date"),
        wave="wave1",
        visibility_rule="cn_macro_empirical_lag",
        topology="vintages",
        availability_phase="POST_CLOSE",
        alignment_mode="vintages_macro",
        max_staleness=timedelta(days=45),
        entity_columns=(),
    ),
    LakeDatasetSpec(
        dataset_key="mkt_fx_commodity_bars_daily",
        family="mkt_fx_commodity",
        relative_template="mkt/fx_commodity_bars_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "symbol"),
        primary_key_columns=("symbol", "trade_date"),
        wave="wave4",
        visibility_rule="next_pre_open_trade_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("symbol",),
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
