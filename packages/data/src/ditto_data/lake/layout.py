"""
Canonical Tier 1 Parquet Golden Lake layout (39 orthogonal tables).

Enforces explicit root paths, year-partitioned vs single-file layout, Zstd
level 3 compression, 64 KiB page index + full statistics, and wave/visibility/
criticality/dependency metadata (local-221 G5B-2 + local-224 G8B).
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
    "AuthorityTier",
    "AvailabilityPhase",
    "CriticalityTier",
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
type CriticalityTier = Literal["C0", "C1", "C2", "C3"]
type AuthorityTier = Literal["statutory_exchange", "official_macro", "vendor_modeled"]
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
    "available_date",
    "financial_available_date",
    "event_available_date",
    "intervals_half_open",
    "us_fred_alfred",
    "cn_macro_vintages",
]


_YEAR_PARTITION_LEN: Final[int] = 4

_CRITICALITY_RANK: Final[dict[CriticalityTier, int]] = {
    "C0": 0,
    "C1": 1,
    "C2": 2,
    "C3": 3,
}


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
    criticality_tier: CriticalityTier = "C2"
    authority_tier: AuthorityTier = "statutory_exchange"
    hard_dependencies: tuple[str, ...] = ()
    soft_ordering_dependencies: tuple[str, ...] = ()
    companion_coverage_anchor: tuple[str, float] | None = None
    require_non_empty_on_open_day: bool = False
    wave4_reread_sessions: int = 0
    wave3_retry_source_suffixes: tuple[str, ...] = ()

    @property
    def criticality_tier_rank(self) -> int:
        """Numeric scheduling priority rank (0 for C0 .. 3 for C3)."""
        return _CRITICALITY_RANK[self.criticality_tier]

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


# 39 canonical <domain>_<singular_entity>_<topology> Tier 1 Parquet tables
_SPECS: Final[tuple[LakeDatasetSpec, ...]] = (
    # --- Equity (7 tables) ---
    LakeDatasetSpec(
        dataset_key="eq_bar_daily",
        family="eq_bar",
        relative_template="eq/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        quarantine_column="adj_status",
        criticality_tier="C0",
        authority_tier="statutory_exchange",
        require_non_empty_on_open_day=True,
        soft_ordering_dependencies=(
            "corp_dividend_events",
            "ref_security_status_intervals",
        ),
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
        criticality_tier="C1",
        authority_tier="statutory_exchange",
        hard_dependencies=("eq_bar_daily",),
        companion_coverage_anchor=("eq_bar_daily", 0.99),
        require_non_empty_on_open_day=True,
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
        criticality_tier="C2",
        authority_tier="vendor_modeled",
        hard_dependencies=("eq_bar_daily",),
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="eq_chip_distribution_daily",
        family="eq_chip_distribution",
        relative_template="eq/chip_distribution_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        auxiliary_permission_degradable=True,
        available_from=date(2018, 1, 2),
        criticality_tier="C2",
        authority_tier="vendor_modeled",
        hard_dependencies=("eq_bar_daily",),
        require_non_empty_on_open_day=True,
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
        criticality_tier="C2",
        authority_tier="statutory_exchange",
        hard_dependencies=("eq_bar_daily",),
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="eq_dragon_tiger_seat_daily",
        family="eq_limit_and_top",
        relative_template="eq/dragon_tiger_seat_daily/{year}.parquet",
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
        criticality_tier="C3",
        authority_tier="statutory_exchange",
        require_non_empty_on_open_day=True,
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
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 3, 31),
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="same_calendar_equi",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
        require_non_empty_on_open_day=True,
    ),
    # --- ETF (3 tables) ---
    LakeDatasetSpec(
        dataset_key="etf_bar_daily",
        family="etf",
        relative_template="etf/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        high_cardinality_daily=True,
        quarantine_column="adj_status",
        criticality_tier="C0",
        authority_tier="statutory_exchange",
        soft_ordering_dependencies=("etf_dividend_events",),
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="etf_nav_daily",
        family="etf",
        relative_template="etf/nav_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave3",
        visibility_rule="available_date",
        high_cardinality_daily=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        criticality_tier="C1",
        authority_tier="statutory_exchange",
        companion_coverage_anchor=("etf_bar_daily", 0.98),
        wave4_reread_sessions=3,
    ),
    LakeDatasetSpec(
        dataset_key="etf_dividend_events",
        family="etf",
        relative_template="etf/dividend_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=("instrument_id", "ann_date", "ex_date", "stage"),
        wave="wave1",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C1",
        authority_tier="statutory_exchange",
    ),
    # --- Index & Sector Flow (5 tables) ---
    LakeDatasetSpec(
        dataset_key="idx_bar_daily",
        family="idx_bar",
        relative_template="idx/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        entity_columns=("instrument_id",),
        criticality_tier="C0",
        authority_tier="statutory_exchange",
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="idx_global_bar_daily",
        family="idx_bar",
        relative_template="idx/global_bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="idx_valuation_daily",
        family="idx_valuation",
        relative_template="idx/valuation_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="available_date",
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="same_calendar_equi",
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
        soft_ordering_dependencies=("idx_bar_daily",),
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="idx_constituent_weight_monthly",
        family="idx_weight",
        relative_template="idx/constituent_weight_monthly/{year}.parquet",
        partitioned_by_year=True,
        date_column="obs_date",
        sort_columns=("obs_date", "index_instrument_id", "instrument_id"),
        primary_key_columns=("index_instrument_id", "instrument_id", "obs_date"),
        wave="monthly",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=45),
        entity_columns=("instrument_id",),
        required_partition_columns=("index_instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="idx_sector_moneyflow_daily",
        family="idx_sector_flow",
        relative_template="idx/sector_moneyflow_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "taxonomy", "sector_code"),
        primary_key_columns=("taxonomy", "sector_code", "trade_date"),
        wave="wave2",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2024, 9, 11),
        entity_columns=("sector_code",),
        required_partition_columns=("taxonomy",),
        criticality_tier="C3",
        authority_tier="vendor_modeled",
        require_non_empty_on_open_day=True,
    ),
    # --- Futures (3 tables) ---
    LakeDatasetSpec(
        dataset_key="fut_cn_bar_daily",
        family="fut_cn",
        relative_template="fut/cn_bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="fut_global_bar_daily",
        family="fut_global",
        relative_template="fut/global_bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="fut_index_basis_daily",
        family="fut_basis",
        relative_template="fut/index_basis_daily.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("instrument_id", "trade_date"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2010, 4, 16),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
        hard_dependencies=("idx_bar_daily", "fut_cn_bar_daily"),
        require_non_empty_on_open_day=True,
    ),
    # --- Crypto (1 table, strictly BTC/ETH/SOL) ---
    LakeDatasetSpec(
        dataset_key="crypto_bar_daily",
        family="crypto",
        relative_template="crypto/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        available_from=date(2017, 8, 17),
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=7),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="vendor_modeled",
    ),
    # --- Rate (2 tables) ---
    LakeDatasetSpec(
        dataset_key="rate_cn_yield_daily",
        family="rate",
        relative_template="rate/cn_yield_daily.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("instrument_id", "trade_date"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        entity_columns=("instrument_id",),
        criticality_tier="C1",
        authority_tier="official_macro",
        # A provisional 17:30 rate can be replaced after evening publication.
        wave3_retry_source_suffixes=("_carry_forward", "+carry_forward_10y"),
        require_non_empty_on_open_day=True,
    ),
    LakeDatasetSpec(
        dataset_key="rate_us_yield_daily",
        family="rate",
        relative_template="rate/us_yield_daily.parquet",
        partitioned_by_year=False,
        date_column="trade_date",
        sort_columns=("instrument_id", "trade_date"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("instrument_id",),
        criticality_tier="C1",
        authority_tier="official_macro",
    ),
    # --- FX (1 table) ---
    LakeDatasetSpec(
        dataset_key="fx_bar_daily",
        family="fx",
        relative_template="fx/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="vendor_modeled",
    ),
    # --- Commodity (1 table) ---
    LakeDatasetSpec(
        dataset_key="commodity_spot_bar_daily",
        family="commodity",
        relative_template="commodity/spot_bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave4",
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=15),
        entity_columns=("instrument_id",),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    # --- Financial Statements & Earnings (3 tables) ---
    LakeDatasetSpec(
        dataset_key="fin_statement_vintages",
        family="fin_statements",
        relative_template="fin/statement_vintages/{year}.parquet",
        partitioned_by_year=True,
        date_column="available_date",
        sort_columns=(
            "instrument_id",
            "available_date",
            "period_end_date",
            "statement_type",
            "report_type",
        ),
        primary_key_columns=(
            "instrument_id",
            "period_end_date",
            "available_date",
            "statement_type",
            "report_type",
        ),
        wave="wave2",
        visibility_rule="financial_available_date",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages",
        criticality_tier="C1",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="fin_metric_vintages",
        family="fin_statements",
        relative_template="fin/metric_vintages.parquet",
        partitioned_by_year=False,
        date_column="available_date",
        sort_columns=("instrument_id", "available_date", "period_end_date"),
        primary_key_columns=("instrument_id", "period_end_date", "available_date"),
        wave="wave2",
        visibility_rule="financial_available_date",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages",
        criticality_tier="C1",
        authority_tier="statutory_exchange",
        hard_dependencies=("fin_statement_vintages",),
    ),
    LakeDatasetSpec(
        dataset_key="fin_earnings_events",
        family="fin_earnings",
        relative_template="fin/earnings_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=(
            "instrument_id",
            "event_type",
            "period_end_date",
            "ann_date",
            "update_flag",
        ),
        wave="wave2",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    # --- Corporate Actions & Shareholder Events (6 tables) ---
    LakeDatasetSpec(
        dataset_key="corp_dividend_events",
        family="corp_events",
        relative_template="corp/dividend_events.parquet",
        partitioned_by_year=False,
        date_column="imp_ann_date",
        sort_columns=("instrument_id", "available_date"),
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
        wave="wave1",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C1",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="corp_repurchase_events",
        family="corp_events",
        relative_template="corp/repurchase_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "stage",
            "cutoff_date",
            "expiration_date",
        ),
        wave="wave2",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="corp_share_unlock_events",
        family="corp_events",
        relative_template="corp/share_unlock_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "unlock_date",
            "holder_name",
            "share_type",
        ),
        wave="wave2",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="corp_insider_trade_events",
        family="corp_events",
        relative_template="corp/insider_trade_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=(
            "instrument_id",
            "ann_date",
            "holder_name",
            "trade_direction",
            "begin_date",
            "close_date",
        ),
        wave="wave2",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="corp_holder_count_events",
        family="corp_events",
        relative_template="corp/holder_count_events.parquet",
        partitioned_by_year=False,
        date_column="ann_date",
        sort_columns=("instrument_id", "available_date"),
        primary_key_columns=("instrument_id", "record_date", "ann_date"),
        wave="weekly",
        visibility_rule="event_available_date",
        auxiliary_permission_degradable=True,
        topology="events",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="events",
        criticality_tier="C3",
        authority_tier="statutory_exchange",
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
        visibility_rule="available_date",
        auxiliary_permission_degradable=True,
        available_from=date(2014, 3, 7),
        topology="grid",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="bounded_asof",
        max_staleness=timedelta(days=21),
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    # --- Reference SCD2 Intervals (3 tables) ---
    LakeDatasetSpec(
        dataset_key="ref_industry_intervals",
        family="ref_intervals",
        relative_template="ref/industry_intervals.parquet",
        partitioned_by_year=False,
        date_column="effective_from",
        sort_columns=("instrument_id", "effective_from", "taxonomy"),
        primary_key_columns=("taxonomy", "instrument_id", "effective_from"),
        wave="monthly",
        visibility_rule="intervals_half_open",
        auxiliary_permission_degradable=True,
        topology="intervals",
        availability_phase="POST_CLOSE",
        alignment_mode="intervals",
        required_partition_columns=("taxonomy",),
        criticality_tier="C1",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="ref_security_status_intervals",
        family="ref_intervals",
        relative_template="ref/security_status_intervals.parquet",
        partitioned_by_year=False,
        date_column="effective_from",
        sort_columns=("instrument_id", "effective_from"),
        primary_key_columns=("instrument_id", "effective_from"),
        wave="wave1",
        visibility_rule="intervals_half_open",
        topology="intervals",
        availability_phase="POST_CLOSE",
        alignment_mode="intervals",
        criticality_tier="C1",
        authority_tier="statutory_exchange",
    ),
    LakeDatasetSpec(
        dataset_key="ref_margin_eligibility_intervals",
        family="ref_intervals",
        relative_template="ref/margin_eligibility_intervals.parquet",
        partitioned_by_year=False,
        date_column="effective_from",
        sort_columns=("instrument_id", "effective_from"),
        primary_key_columns=("instrument_id", "effective_from"),
        wave="wave4",
        visibility_rule="intervals_half_open",
        auxiliary_permission_degradable=True,
        topology="intervals",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="intervals",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    # --- Macro Vintages (2 tables) ---
    LakeDatasetSpec(
        dataset_key="macro_us_indicator_vintages",
        family="macro_us",
        relative_template="macro/us_indicator_vintages.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "available_date", "obs_date"),
        primary_key_columns=("indicator_code", "obs_date", "available_date"),
        wave="wave4",
        visibility_rule="us_fred_alfred",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages_macro",
        max_staleness=timedelta(days=45),
        entity_columns=(),
        criticality_tier="C2",
        authority_tier="official_macro",
    ),
    LakeDatasetSpec(
        dataset_key="macro_cn_indicator_vintages",
        family="macro_cn",
        relative_template="macro/cn_indicator_vintages.parquet",
        partitioned_by_year=False,
        date_column="obs_date",
        sort_columns=("indicator_code", "available_date", "obs_date"),
        primary_key_columns=("indicator_code", "obs_date", "available_date"),
        wave="wave3",
        visibility_rule="cn_macro_vintages",
        topology="vintages",
        availability_phase="NEXT_PRE_OPEN",
        alignment_mode="vintages_macro",
        max_staleness=timedelta(days=45),
        entity_columns=(),
        criticality_tier="C2",
        authority_tier="official_macro",
    ),
    # --- Convertible Bonds (1 table) ---
    LakeDatasetSpec(
        dataset_key="cb_bar_daily",
        family="cb",
        relative_template="cb/bar_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2018, 1, 2),
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
    ),
    # --- Exchange Repo Rates (1 table) ---
    LakeDatasetSpec(
        dataset_key="rate_exchange_repo_daily",
        family="rate_repo",
        relative_template="rate/exchange_repo_daily/{year}.parquet",
        partitioned_by_year=True,
        date_column="trade_date",
        sort_columns=("trade_date", "instrument_id"),
        primary_key_columns=("instrument_id", "trade_date"),
        wave="wave1",
        visibility_rule="post_close_trade_date",
        auxiliary_permission_degradable=True,
        available_from=date(2015, 1, 5),
        topology="grid",
        availability_phase="POST_CLOSE",
        alignment_mode="same_calendar_equi",
        criticality_tier="C2",
        authority_tier="statutory_exchange",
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
