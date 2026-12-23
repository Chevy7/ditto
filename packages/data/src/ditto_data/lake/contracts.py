"""
OpenBB-style declarative ``LakeFieldContract`` registry and Parquet lineage metadata.

Single source of truth for all 39 canonical Data Lake v2 tables (G5B-2 + G8B + S4C):
- Pure ``instrument_id: Int64`` identity (zero ``ticker``/``source`` columns)
- Canonical financial English column names (zero pinyin/typos/AIP-140 ``_pct`` bugs)
- Polars column types, physical dimensions, nullable & enum domains
- Upstream vendor endpoint, raw field name, and physical scaling factor
- Deterministic Parquet footer metadata serialization & readback validation
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, TypedDict, Unpack

import orjson
import polars as pl

__all__ = [
    "LAKE_FIELD_CONTRACTS",
    "PARQUET_METADATA_DATASET_KEY",
    "PARQUET_METADATA_FIELD_CONTRACTS_KEY",
    "PARQUET_METADATA_SCHEMA_VERSION_KEY",
    "PARQUET_SCHEMA_VERSION",
    "FieldDimension",
    "LakeFieldContract",
    "build_parquet_lineage_metadata",
    "get_lake_field_contract",
    "get_lake_field_contracts",
    "parse_parquet_lineage_metadata",
    "validate_parquet_lineage_metadata",
]

type FieldDimension = Literal[
    "id",
    "code",
    "date",
    "enum",
    "text",
    "boolean",
    "price_cny",
    "currency_cny",
    "price_native",
    "shares",
    "count",
    "decimal_rate",
    "multiple",
    "index_level",
]

PARQUET_METADATA_SCHEMA_VERSION_KEY: Final[str] = "ditto.schema_version"
PARQUET_METADATA_DATASET_KEY: Final[str] = "ditto.dataset_key"
PARQUET_METADATA_FIELD_CONTRACTS_KEY: Final[str] = "ditto.field_contracts"
PARQUET_SCHEMA_VERSION: Final[str] = "lake-v2-canonical-2"


@dataclass(frozen=True, slots=True)
class LakeFieldContract:
    """Declarative vendor-to-canonical field governance contract."""

    canonical_name: str
    dtype: pl.DataType | type[pl.DataType]
    dimension: FieldDimension
    vendor_endpoint: str
    vendor_field: str
    vendor_scale: float = 1.0
    nullable: bool = True
    allowed_values: frozenset[str] | None = None
    optional_on_write: bool = False

    def to_metadata_dict(self) -> dict[str, object]:
        """Serialize field lineage contract for Parquet footer metadata."""
        payload: dict[str, object] = {
            "dimension": self.dimension,
            "dtype": str(self.dtype),
            "nullable": self.nullable,
            "vendor_endpoint": self.vendor_endpoint,
            "vendor_field": self.vendor_field,
            "vendor_scale": self.vendor_scale,
        }
        if self.allowed_values is not None:
            payload["allowed_values"] = sorted(self.allowed_values)
        return payload


class _FieldFlags(TypedDict, total=False):
    nullable: bool
    allowed: frozenset[str] | None
    optional: bool


def _fc(
    name: str,
    dtype: pl.DataType | type[pl.DataType],
    dimension: FieldDimension,
    endpoint: str,
    vendor_field: str,
    scale: float = 1.0,
    **flags: Unpack[_FieldFlags],
) -> LakeFieldContract:
    return LakeFieldContract(
        canonical_name=name,
        dtype=dtype,
        dimension=dimension,
        vendor_endpoint=endpoint,
        vendor_field=vendor_field,
        vendor_scale=scale,
        nullable=flags.get("nullable", True),
        allowed_values=flags.get("allowed"),
        optional_on_write=flags.get("optional", False),
    )


def _iid(endpoint: str = "reference.instrument") -> LakeFieldContract:
    return _fc(
        "instrument_id", pl.Int64, "id", endpoint, "instrument_id", nullable=False
    )


def _event_lifecycle_fields(
    endpoint: str, *, include_stage: bool = False
) -> tuple[LakeFieldContract, ...]:
    fields: list[LakeFieldContract] = [
        _fc(
            "available_date",
            pl.Date,
            "date",
            endpoint,
            "available_date",
            nullable=False,
        ),
        _fc("event_key", pl.String, "code", endpoint, "event_key", nullable=False),
    ]
    if include_stage:
        fields.append(
            _fc(
                "event_stage",
                pl.String,
                "enum",
                endpoint,
                "event_stage",
                nullable=False,
            )
        )
    fields.extend(
        (
            _fc(
                "is_cancelled",
                pl.Boolean,
                "boolean",
                endpoint,
                "is_cancelled",
                nullable=False,
            ),
            _fc(
                "superseded_date",
                pl.Date,
                "date",
                endpoint,
                "superseded_date",
                nullable=False,
            ),
        )
    )
    return tuple(fields)


def _interval_boundary_fields(endpoint: str) -> tuple[LakeFieldContract, ...]:
    return (
        _fc(
            "raw_effective_from",
            pl.Date,
            "date",
            endpoint,
            "raw_effective_from",
            nullable=False,
        ),
        _fc(
            "effective_from",
            pl.Date,
            "date",
            endpoint,
            "effective_from",
            nullable=False,
        ),
        _fc(
            "effective_to",
            pl.Date,
            "date",
            endpoint,
            "effective_to",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            endpoint,
            "available_date",
            nullable=False,
        ),
    )


_ADJ_STATUS_ENUM: Final[frozenset[str]] = frozenset({"OK", "SUSPECT_JUMP", "MISSING"})
_STATEMENT_TYPE_ENUM: Final[frozenset[str]] = frozenset(
    {"income", "balance", "cashflow"}
)
_LIMIT_TYPE_ENUM: Final[frozenset[str]] = frozenset({"U", "D", "Z"})
_TRADE_DIRECTION_ENUM: Final[frozenset[str]] = frozenset({"increase", "decrease"})
_INDUSTRY_TAXONOMY_ENUM: Final[frozenset[str]] = frozenset(
    {"sw_2014", "sw_2021", "sw_pit"}
)


LAKE_FIELD_CONTRACTS: Final[dict[str, tuple[LakeFieldContract, ...]]] = {
    # 1. eq_bar_daily
    "eq_bar_daily": (
        _iid(),
        _fc(
            "trade_date", pl.Date, "date", "tushare.daily", "trade_date", nullable=False
        ),
        _fc("open", pl.Float64, "price_cny", "tushare.daily", "open"),
        _fc("high", pl.Float64, "price_cny", "tushare.daily", "high"),
        _fc("low", pl.Float64, "price_cny", "tushare.daily", "low"),
        _fc("close", pl.Float64, "price_cny", "tushare.daily", "close"),
        _fc("pre_close", pl.Float64, "price_cny", "tushare.daily", "pre_close"),
        _fc("volume", pl.Float64, "shares", "tushare.daily", "vol", 100.0),
        _fc("amount", pl.Float64, "currency_cny", "tushare.daily", "amount", 1_000.0),
        _fc("adj_factor", pl.Float64, "multiple", "tushare.adj_factor", "adj_factor"),
        _fc("up_limit", pl.Float64, "price_cny", "tushare.stk_limit", "up_limit"),
        _fc("down_limit", pl.Float64, "price_cny", "tushare.stk_limit", "down_limit"),
        _fc("limit_rule", pl.String, "enum", "derived.price_limits", "limit_rule"),
        _fc(
            "limit_source",
            pl.String,
            "enum",
            "derived.price_limits",
            "limit_source",
            optional=True,
        ),
        _fc("is_suspended", pl.Boolean, "boolean", "tushare.suspend_d", "suspend_type"),
        _fc(
            "suspend_timing",
            pl.String,
            "text",
            "tushare.suspend_d",
            "suspend_timing",
            optional=True,
        ),
        _fc(
            "adj_status",
            pl.String,
            "enum",
            "derived.adj_quarantine",
            "adj_status",
            allowed=_ADJ_STATUS_ENUM,
        ),
    ),
    # 2. eq_valuation_daily
    "eq_valuation_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.daily_basic",
            "trade_date",
            nullable=False,
        ),
        _fc("pe", pl.Float64, "multiple", "tushare.daily_basic", "pe"),
        _fc("pe_ttm", pl.Float64, "multiple", "tushare.daily_basic", "pe_ttm"),
        _fc("pb", pl.Float64, "multiple", "tushare.daily_basic", "pb"),
        _fc("ps", pl.Float64, "multiple", "tushare.daily_basic", "ps"),
        _fc("ps_ttm", pl.Float64, "multiple", "tushare.daily_basic", "ps_ttm"),
        _fc(
            "dividend_yield",
            pl.Float64,
            "decimal_rate",
            "tushare.daily_basic",
            "dv_ratio",
            0.01,
        ),
        _fc(
            "dividend_yield_ttm",
            pl.Float64,
            "decimal_rate",
            "tushare.daily_basic",
            "dv_ttm",
            0.01,
        ),
        _fc(
            "total_market_cap",
            pl.Float64,
            "currency_cny",
            "tushare.daily_basic",
            "total_mv",
            10_000.0,
        ),
        _fc(
            "float_market_cap",
            pl.Float64,
            "currency_cny",
            "tushare.daily_basic",
            "circ_mv",
            10_000.0,
        ),
        _fc(
            "total_shares",
            pl.Float64,
            "shares",
            "tushare.daily_basic",
            "total_share",
            10_000.0,
            optional=True,
        ),
        _fc(
            "float_shares",
            pl.Float64,
            "shares",
            "tushare.daily_basic",
            "float_share",
            10_000.0,
            optional=True,
        ),
        _fc(
            "free_float_shares",
            pl.Float64,
            "shares",
            "tushare.daily_basic",
            "free_share",
            10_000.0,
        ),
        _fc(
            "free_float_turnover_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.daily_basic",
            "turnover_rate_f",
            0.01,
        ),
        _fc(
            "volume_ratio",
            pl.Float64,
            "multiple",
            "tushare.daily_basic",
            "volume_ratio",
        ),
    ),
    # 3. eq_moneyflow_daily
    "eq_moneyflow_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.moneyflow",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "source_caliber",
            pl.String,
            "enum",
            "derived.moneyflow",
            "source_caliber",
            nullable=False,
        ),
        _fc(
            "net_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "net_mf_amount",
            10_000.0,
        ),
        _fc(
            "buy_elg_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "buy_elg_amount",
            10_000.0,
        ),
        _fc(
            "sell_elg_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "sell_elg_amount",
            10_000.0,
        ),
        _fc(
            "buy_lg_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "buy_lg_amount",
            10_000.0,
        ),
        _fc(
            "sell_lg_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "sell_lg_amount",
            10_000.0,
        ),
        _fc(
            "buy_md_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "buy_md_amount",
            10_000.0,
        ),
        _fc(
            "sell_md_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "sell_md_amount",
            10_000.0,
        ),
        _fc(
            "buy_sm_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "buy_sm_amount",
            10_000.0,
        ),
        _fc(
            "sell_sm_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow",
            "sell_sm_amount",
            10_000.0,
        ),
        _fc(
            "net_amount_rate",
            pl.Float64,
            "decimal_rate",
            "derived.moneyflow",
            "net_amount_rate",
        ),
    ),
    # 4. eq_chip_distribution_daily
    "eq_chip_distribution_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.cyq_perf",
            "trade_date",
            nullable=False,
        ),
        _fc("hist_low_price", pl.Float64, "price_cny", "tushare.cyq_perf", "his_low"),
        _fc("hist_high_price", pl.Float64, "price_cny", "tushare.cyq_perf", "his_high"),
        _fc("chip_cost_p05", pl.Float64, "price_cny", "tushare.cyq_perf", "cost_5pct"),
        _fc("chip_cost_p15", pl.Float64, "price_cny", "tushare.cyq_perf", "cost_15pct"),
        _fc("chip_cost_p50", pl.Float64, "price_cny", "tushare.cyq_perf", "cost_50pct"),
        _fc("chip_cost_p85", pl.Float64, "price_cny", "tushare.cyq_perf", "cost_85pct"),
        _fc("chip_cost_p95", pl.Float64, "price_cny", "tushare.cyq_perf", "cost_95pct"),
        _fc(
            "weighted_avg_cost",
            pl.Float64,
            "price_cny",
            "tushare.cyq_perf",
            "weight_avg",
        ),
        _fc(
            "winner_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.cyq_perf",
            "winner_rate",
            0.01,
        ),
    ),
    # 5. eq_limit_hit_daily
    "eq_limit_hit_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.limit_list_d",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "limit_type",
            pl.String,
            "enum",
            "tushare.limit_list_d",
            "limit",
            nullable=False,
            allowed=_LIMIT_TYPE_ENUM,
        ),
        _fc(
            "limit_turnover_amount",
            pl.Float64,
            "currency_cny",
            "tushare.limit_list_d",
            "limit_amount",
        ),
        _fc(
            "seal_order_amount",
            pl.Float64,
            "currency_cny",
            "tushare.limit_list_d",
            "fd_amount",
            optional=True,
        ),
        _fc(
            "first_seal_time",
            pl.String,
            "text",
            "tushare.limit_list_d",
            "first_time",
            optional=True,
        ),
        _fc(
            "last_seal_time",
            pl.String,
            "text",
            "tushare.limit_list_d",
            "last_time",
            optional=True,
        ),
        _fc("open_times", pl.Int64, "count", "tushare.limit_list_d", "open_times"),
        _fc(
            "limit_streak_stat",
            pl.String,
            "text",
            "tushare.limit_list_d",
            "up_stat",
            optional=True,
        ),
        _fc("limit_times", pl.Int64, "count", "tushare.limit_list_d", "limit_times"),
    ),
    # 6. eq_dragon_tiger_seat_daily
    "eq_dragon_tiger_seat_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.top_inst",
            "trade_date",
            nullable=False,
        ),
        _fc("side", pl.String, "enum", "tushare.top_inst", "side", nullable=False),
        _fc(
            "seat_name",
            pl.String,
            "text",
            "tushare.top_inst",
            "exalter",
            nullable=False,
        ),
        _fc("reason", pl.String, "text", "tushare.top_inst", "reason", nullable=False),
        _fc("buy_amount", pl.Float64, "currency_cny", "tushare.top_inst", "buy"),
        _fc("sell_amount", pl.Float64, "currency_cny", "tushare.top_inst", "sell"),
        _fc(
            "net_buy_amount", pl.Float64, "currency_cny", "tushare.top_inst", "net_buy"
        ),
    ),
    # 7. eq_margin_daily
    "eq_margin_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.margin_detail",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.margin_detail",
            "available_date",
            nullable=False,
        ),
        _fc(
            "margin_buy_balance",
            pl.Float64,
            "currency_cny",
            "tushare.margin_detail",
            "rzye",
        ),
        _fc(
            "margin_buy_amount",
            pl.Float64,
            "currency_cny",
            "tushare.margin_detail",
            "rzmre",
        ),
        _fc(
            "margin_repay_amount",
            pl.Float64,
            "currency_cny",
            "tushare.margin_detail",
            "rzche",
            optional=True,
        ),
        _fc(
            "short_sell_balance",
            pl.Float64,
            "currency_cny",
            "tushare.margin_detail",
            "rqye",
        ),
        _fc(
            "short_sell_volume", pl.Float64, "shares", "tushare.margin_detail", "rqmcl"
        ),
        _fc(
            "short_sell_balance_shares",
            pl.Float64,
            "shares",
            "tushare.margin_detail",
            "rqyl",
            optional=True,
        ),
        _fc(
            "total_margin_short_balance",
            pl.Float64,
            "currency_cny",
            "tushare.margin_detail",
            "rzrqye",
            optional=True,
        ),
    ),
    # 8. etf_bar_daily
    "etf_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.fund_daily",
            "trade_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "price_cny", "tushare.fund_daily", "open"),
        _fc("high", pl.Float64, "price_cny", "tushare.fund_daily", "high"),
        _fc("low", pl.Float64, "price_cny", "tushare.fund_daily", "low"),
        _fc("close", pl.Float64, "price_cny", "tushare.fund_daily", "close"),
        _fc("pre_close", pl.Float64, "price_cny", "tushare.fund_daily", "pre_close"),
        _fc("volume", pl.Float64, "shares", "tushare.fund_daily", "vol", 100.0),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.fund_daily",
            "amount",
            1_000.0,
        ),
        _fc("adj_factor", pl.Float64, "multiple", "tushare.fund_adj", "adj_factor"),
        _fc(
            "up_limit",
            pl.Float64,
            "price_cny",
            "tushare.etf_limit",
            "up_limit",
            optional=True,
        ),
        _fc(
            "down_limit",
            pl.Float64,
            "price_cny",
            "tushare.etf_limit",
            "down_limit",
            optional=True,
        ),
        _fc(
            "limit_rule",
            pl.String,
            "enum",
            "derived.price_limits",
            "limit_rule",
            optional=True,
        ),
        _fc(
            "limit_source",
            pl.String,
            "enum",
            "derived.price_limits",
            "limit_source",
            optional=True,
        ),
        _fc(
            "adj_status",
            pl.String,
            "enum",
            "derived.adj_quarantine",
            "adj_status",
            allowed=_ADJ_STATUS_ENUM,
        ),
    ),
    # 9. etf_nav_daily
    "etf_nav_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.fund_nav",
            "nav_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.etf_nav",
            "available_date",
            nullable=False,
        ),
        _fc("unit_nav", pl.Float64, "price_cny", "tushare.fund_nav", "unit_nav"),
        _fc("accum_nav", pl.Float64, "price_cny", "tushare.fund_nav", "accum_nav"),
        _fc(
            "fund_shares",
            pl.Float64,
            "shares",
            "tushare.etf_share_size",
            "total_share",
            10_000.0,
            optional=True,
        ),
        _fc(
            "share_available_date",
            pl.Date,
            "date",
            "derived.etf_share",
            "share_available_date",
            optional=True,
        ),
    ),
    # 10. etf_dividend_events
    "etf_dividend_events": (
        _iid(),
        _fc(
            "ann_date", pl.Date, "date", "tushare.fund_div", "ann_date", nullable=False
        ),
        *_event_lifecycle_fields("derived.fund_div"),
        _fc(
            "imp_ann_date",
            pl.Date,
            "date",
            "tushare.fund_div",
            "imp_anndate",
            optional=True,
        ),
        _fc(
            "base_date", pl.Date, "date", "tushare.fund_div", "base_date", optional=True
        ),
        _fc("stage", pl.String, "enum", "tushare.fund_div", "div_proc", optional=True),
        _fc("ex_date", pl.Date, "date", "tushare.fund_div", "ex_date"),
        _fc("record_date", pl.Date, "date", "tushare.fund_div", "record_date"),
        _fc("pay_date", pl.Date, "date", "tushare.fund_div", "pay_date"),
        _fc(
            "earnings_pay_date",
            pl.Date,
            "date",
            "tushare.fund_div",
            "earpay_date",
            optional=True,
        ),
        _fc(
            "net_ex_date",
            pl.Date,
            "date",
            "tushare.fund_div",
            "net_ex_date",
            optional=True,
        ),
        _fc(
            "cash_div_per_unit", pl.Float64, "price_cny", "tushare.fund_div", "div_cash"
        ),
        _fc(
            "base_unit",
            pl.Float64,
            "shares",
            "tushare.fund_div",
            "base_unit",
            optional=True,
        ),
        _fc(
            "distributable_earnings",
            pl.Float64,
            "currency_cny",
            "tushare.fund_div",
            "ear_distr",
            optional=True,
        ),
        _fc(
            "distributed_amount",
            pl.Float64,
            "currency_cny",
            "tushare.fund_div",
            "ear_amount",
            optional=True,
        ),
        _fc(
            "account_date",
            pl.Date,
            "date",
            "tushare.fund_div",
            "account_date",
            optional=True,
        ),
        _fc(
            "base_year",
            pl.String,
            "text",
            "tushare.fund_div",
            "base_year",
            optional=True,
        ),
    ),
    # 11. idx_bar_daily (domestic CN indices only)
    "idx_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.index_daily",
            "trade_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "index_level", "tushare.index_daily", "open"),
        _fc("high", pl.Float64, "index_level", "tushare.index_daily", "high"),
        _fc("low", pl.Float64, "index_level", "tushare.index_daily", "low"),
        _fc("close", pl.Float64, "index_level", "tushare.index_daily", "close"),
        _fc("pre_close", pl.Float64, "index_level", "tushare.index_daily", "pre_close"),
        _fc("volume", pl.Float64, "shares", "tushare.index_daily", "vol", 100.0),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.index_daily",
            "amount",
            1_000.0,
        ),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.index_daily",
            "pct_chg",
            0.01,
        ),
    ),
    # 12. idx_global_bar_daily (global/overseas indices)
    "idx_global_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.index_global",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.index_global",
            "available_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "index_level", "tushare.index_global", "open"),
        _fc("high", pl.Float64, "index_level", "tushare.index_global", "high"),
        _fc("low", pl.Float64, "index_level", "tushare.index_global", "low"),
        _fc("close", pl.Float64, "index_level", "tushare.index_global", "close"),
        _fc(
            "pre_close", pl.Float64, "index_level", "tushare.index_global", "pre_close"
        ),
        _fc(
            "volume", pl.Float64, "shares", "tushare.index_global", "vol", optional=True
        ),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.index_global",
            "amount",
            optional=True,
        ),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.index_global",
            "pct_chg",
            0.01,
        ),
    ),
    # 13. idx_valuation_daily
    "idx_valuation_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.index_dailybasic",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.index_dailybasic",
            "available_date",
            nullable=False,
        ),
        _fc(
            "total_market_cap",
            pl.Float64,
            "currency_cny",
            "tushare.index_dailybasic",
            "total_mv",
            10_000.0,
        ),
        _fc(
            "float_market_cap",
            pl.Float64,
            "currency_cny",
            "tushare.index_dailybasic",
            "float_mv",
            10_000.0,
        ),
        _fc("pe", pl.Float64, "multiple", "tushare.index_dailybasic", "pe"),
        _fc("pe_ttm", pl.Float64, "multiple", "tushare.index_dailybasic", "pe_ttm"),
        _fc("pb", pl.Float64, "multiple", "tushare.index_dailybasic", "pb"),
        _fc(
            "turnover_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.index_dailybasic",
            "turnover_rate",
            0.01,
        ),
        _fc(
            "free_float_turnover_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.index_dailybasic",
            "turnover_rate_f",
            0.01,
            optional=True,
        ),
    ),
    # 14. idx_constituent_weight_monthly
    "idx_constituent_weight_monthly": (
        _fc(
            "index_instrument_id",
            pl.Int64,
            "id",
            "reference.instrument",
            "instrument_id",
            nullable=False,
        ),
        _iid(),
        _fc(
            "obs_date",
            pl.Date,
            "date",
            "tushare.index_weight",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.index_weight",
            "available_date",
            nullable=False,
        ),
        _fc(
            "weight",
            pl.Float64,
            "decimal_rate",
            "tushare.index_weight",
            "weight",
            0.01,
            nullable=False,
        ),
    ),
    # 15. idx_sector_moneyflow_daily
    "idx_sector_moneyflow_daily": (
        _fc(
            "taxonomy",
            pl.String,
            "enum",
            "derived.sector_moneyflow",
            "taxonomy",
            nullable=False,
        ),
        _fc(
            "sector_code",
            pl.String,
            "code",
            "tushare.moneyflow_ind_ths",
            "ts_code",
            nullable=False,
        ),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.moneyflow_ind_ths",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.moneyflow_ind_ths",
            "pct_change",
            0.01,
        ),
        _fc(
            "constituent_count",
            pl.Int64,
            "count",
            "tushare.moneyflow_ind_ths",
            "company_num",
        ),
        _fc(
            "net_buy_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow_ind_ths",
            "net_buy_amount",
            100_000_000.0,
        ),
        _fc(
            "net_sell_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow_ind_ths",
            "net_sell_amount",
            100_000_000.0,
        ),
        _fc(
            "net_amount",
            pl.Float64,
            "currency_cny",
            "tushare.moneyflow_ind_ths",
            "net_amount",
            100_000_000.0,
        ),
    ),
    # 16. fut_index_basis_daily
    "fut_index_basis_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.fut_daily",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "dominant_contract",
            pl.String,
            "code",
            "tushare.fut_mapping",
            "mapping_ts_code",
            optional=True,
        ),
        _fc("futures_close", pl.Float64, "index_level", "tushare.fut_daily", "close"),
        _fc("futures_settle", pl.Float64, "index_level", "tushare.fut_daily", "settle"),
        _fc(
            "pre_settle",
            pl.Float64,
            "index_level",
            "tushare.fut_daily",
            "pre_settle",
            optional=True,
        ),
        _fc("spot_close", pl.Float64, "index_level", "tushare.index_daily", "close"),
        _fc("basis", pl.Float64, "index_level", "derived.futures_basis", "basis"),
        _fc(
            "basis_rate",
            pl.Float64,
            "decimal_rate",
            "derived.futures_basis",
            "basis_rate",
        ),
        _fc(
            "annualized_basis_rate",
            pl.Float64,
            "decimal_rate",
            "derived.futures_basis",
            "annualized_basis_rate",
        ),
        _fc(
            "days_to_expiry",
            pl.Int32,
            "count",
            "derived.futures_basis",
            "days_to_expiry",
            optional=True,
        ),
        _fc(
            "is_roll_day",
            pl.Boolean,
            "boolean",
            "derived.futures_basis",
            "is_roll_day",
            optional=True,
        ),
        _fc("volume", pl.Float64, "shares", "tushare.fut_daily", "vol"),
        _fc("open_interest", pl.Float64, "shares", "tushare.fut_daily", "oi"),
    ),
    # 17. rate_cn_yield_daily
    "rate_cn_yield_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.yc_cb",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "yield_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.yc_cb",
            "yield",
            0.01,
            nullable=False,
        ),
    ),
    # 18. rate_us_yield_daily
    "rate_us_yield_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "fred.observations",
            "date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.us_yield",
            "available_date",
            nullable=False,
        ),
        _fc(
            "yield_rate",
            pl.Float64,
            "decimal_rate",
            "fred.observations",
            "value",
            0.01,
            nullable=False,
        ),
    ),
    # 19. fx_bar_daily
    "fx_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "twelvedata.time_series",
            "datetime",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.fx_daily",
            "available_date",
            nullable=False,
        ),
        _fc(
            "open",
            pl.Float64,
            "price_native",
            "twelvedata.time_series",
            "open",
            optional=True,
        ),
        _fc(
            "high",
            pl.Float64,
            "price_native",
            "twelvedata.time_series",
            "high",
            optional=True,
        ),
        _fc(
            "low",
            pl.Float64,
            "price_native",
            "twelvedata.time_series",
            "low",
            optional=True,
        ),
        _fc("close", pl.Float64, "price_native", "twelvedata.time_series", "close"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_native",
            "derived.fx_daily",
            "pre_close",
            optional=True,
        ),
        _fc(
            "change_rate", pl.Float64, "decimal_rate", "derived.fx_daily", "change_rate"
        ),
    ),
    # 20. commodity_spot_bar_daily
    "commodity_spot_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.sge_daily",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.commodity_spot",
            "available_date",
            nullable=False,
        ),
        _fc(
            "open",
            pl.Float64,
            "price_native",
            "tushare.sge_daily",
            "open",
            optional=True,
        ),
        _fc(
            "high",
            pl.Float64,
            "price_native",
            "tushare.sge_daily",
            "high",
            optional=True,
        ),
        _fc(
            "low", pl.Float64, "price_native", "tushare.sge_daily", "low", optional=True
        ),
        _fc("close", pl.Float64, "price_native", "tushare.sge_daily", "close"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_native",
            "derived.commodity_spot",
            "pre_close",
            optional=True,
        ),
        _fc("volume", pl.Float64, "shares", "tushare.sge_daily", "vol", optional=True),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.sge_daily",
            "amount",
            optional=True,
        ),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "derived.commodity_spot",
            "change_rate",
        ),
    ),
    # 21. fin_statement_vintages
    "fin_statement_vintages": (
        _iid(),
        _fc(
            "period_end_date",
            pl.Date,
            "date",
            "tushare.financial_vip",
            "end_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.financial_vip",
            "available_date",
            nullable=False,
        ),
        _fc("first_ann_date", pl.Date, "date", "tushare.financial_vip", "f_ann_date"),
        _fc("ann_date", pl.Date, "date", "tushare.financial_vip", "ann_date"),
        _fc(
            "statement_type",
            pl.String,
            "enum",
            "derived.financial_vip",
            "statement_type",
            nullable=False,
            allowed=_STATEMENT_TYPE_ENUM,
        ),
        _fc(
            "report_type",
            pl.Int64,
            "count",
            "tushare.financial_vip",
            "report_type",
            nullable=False,
        ),
        _fc("update_flag", pl.Int64, "count", "tushare.financial_vip", "update_flag"),
        _fc(
            "company_type",
            pl.String,
            "enum",
            "tushare.financial_vip",
            "comp_type",
            optional=True,
        ),
        _fc(
            "period_type",
            pl.String,
            "enum",
            "tushare.financial_vip",
            "end_type",
            optional=True,
        ),
        _fc(
            "total_revenue",
            pl.Float64,
            "currency_cny",
            "tushare.income_vip",
            "total_revenue",
        ),
        _fc(
            "operating_cost",
            pl.Float64,
            "currency_cny",
            "tushare.income_vip",
            "oper_cost",
            optional=True,
        ),
        _fc(
            "operating_profit",
            pl.Float64,
            "currency_cny",
            "tushare.income_vip",
            "operate_profit",
            optional=True,
        ),
        _fc(
            "net_profit_parent",
            pl.Float64,
            "currency_cny",
            "tushare.income_vip",
            "n_income_attr_p",
        ),
        _fc(
            "basic_eps",
            pl.Float64,
            "price_cny",
            "tushare.income_vip",
            "basic_eps",
            optional=True,
        ),
        _fc(
            "rd_expense",
            pl.Float64,
            "currency_cny",
            "tushare.income_vip",
            "rd_exp",
            optional=True,
        ),
        _fc(
            "total_shares",
            pl.Float64,
            "shares",
            "tushare.balancesheet_vip",
            "total_share",
            optional=True,
        ),
        _fc(
            "total_assets",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "total_assets",
        ),
        _fc(
            "total_liabilities",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "total_liab",
        ),
        _fc(
            "parent_equity",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "total_hldr_eqy_exc_min_int",
        ),
        _fc(
            "cash_and_equivalents",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "money_cap",
            optional=True,
        ),
        _fc(
            "total_current_assets",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "total_cur_assets",
            optional=True,
        ),
        _fc(
            "total_current_liabilities",
            pl.Float64,
            "currency_cny",
            "tushare.balancesheet_vip",
            "total_cur_liab",
            optional=True,
        ),
        _fc(
            "operating_cash_flow",
            pl.Float64,
            "currency_cny",
            "tushare.cashflow_vip",
            "n_cashflow_act",
        ),
        _fc(
            "capex",
            pl.Float64,
            "currency_cny",
            "tushare.cashflow_vip",
            "c_pay_acq_const_fiolta",
            optional=True,
        ),
        _fc(
            "free_cashflow",
            pl.Float64,
            "currency_cny",
            "tushare.cashflow_vip",
            "free_cashflow",
            optional=True,
        ),
    ),
    # 22. fin_metric_vintages
    "fin_metric_vintages": (
        _iid(),
        _fc(
            "period_end_date",
            pl.Date,
            "date",
            "derived.financial_ttm",
            "end_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.financial_ttm",
            "available_date",
            nullable=False,
        ),
        _fc("first_ann_date", pl.Date, "date", "derived.financial_ttm", "f_ann_date"),
        _fc("ann_date", pl.Date, "date", "derived.financial_ttm", "ann_date"),
        _fc(
            "revenue_q",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "revenue_q",
        ),
        _fc(
            "net_profit_q",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "net_profit_q",
        ),
        _fc(
            "revenue_ttm",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "revenue_ttm",
        ),
        _fc(
            "net_profit_ttm",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "net_profit_ttm",
        ),
        _fc(
            "deducted_net_profit_ttm",
            pl.Float64,
            "currency_cny",
            "tushare.fina_indicator_vip",
            "profit_dedt",
        ),
        _fc("roe_q", pl.Float64, "decimal_rate", "derived.financial_ttm", "roe_q"),
        _fc(
            "fcff_ttm", pl.Float64, "currency_cny", "tushare.fina_indicator_vip", "fcff"
        ),
        _fc(
            "op_profit_q",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "op_profit_q",
            optional=True,
        ),
        _fc(
            "op_profit_ttm",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "op_profit_ttm",
            optional=True,
        ),
        _fc(
            "ocf_q",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "ocf_q",
            optional=True,
        ),
        _fc(
            "ocf_ttm",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "ocf_ttm",
            optional=True,
        ),
        _fc(
            "deducted_net_profit_q",
            pl.Float64,
            "currency_cny",
            "tushare.fina_indicator_vip",
            "q_dtprofit",
            optional=True,
        ),
        _fc(
            "fcff_q",
            pl.Float64,
            "currency_cny",
            "derived.financial_ttm",
            "fcff_q",
            optional=True,
        ),
        _fc(
            "eps_q",
            pl.Float64,
            "price_cny",
            "derived.financial_ttm",
            "eps_q",
            optional=True,
        ),
        _fc(
            "eps_ttm",
            pl.Float64,
            "price_cny",
            "derived.financial_ttm",
            "eps_ttm",
            optional=True,
        ),
        _fc(
            "roe_ttm",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "roe_ttm",
            optional=True,
        ),
        _fc(
            "roa_ttm",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "roa_ttm",
            optional=True,
        ),
        _fc(
            "gross_margin",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "gross_margin",
            optional=True,
        ),
        _fc(
            "net_margin",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "net_margin",
            optional=True,
        ),
        _fc(
            "debt_to_assets",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "debt_to_assets",
            optional=True,
        ),
        _fc(
            "current_ratio",
            pl.Float64,
            "multiple",
            "tushare.fina_indicator_vip",
            "current_ratio",
            optional=True,
        ),
        _fc(
            "bps",
            pl.Float64,
            "price_cny",
            "tushare.fina_indicator_vip",
            "bps",
            optional=True,
        ),
        _fc(
            "ocf_per_share",
            pl.Float64,
            "price_cny",
            "tushare.fina_indicator_vip",
            "ocfps",
            optional=True,
        ),
        _fc(
            "revenue_yoy_q",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "revenue_yoy_q",
            optional=True,
        ),
        _fc(
            "net_profit_yoy_q",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "net_profit_yoy_q",
            optional=True,
        ),
        _fc(
            "op_profit_yoy_q",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "op_profit_yoy_q",
            optional=True,
        ),
        _fc(
            "deducted_net_profit_yoy_q",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "deducted_net_profit_yoy_q",
            optional=True,
        ),
        _fc(
            "eps_yoy_q",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "eps_yoy_q",
            optional=True,
        ),
        _fc(
            "roe_delta_yoy",
            pl.Float64,
            "decimal_rate",
            "derived.financial_ttm",
            "roe_delta_yoy",
            optional=True,
        ),
        _fc(
            "roe_stability_8q",
            pl.Float64,
            "multiple",
            "derived.financial_ttm",
            "roe_stability_8q",
            optional=True,
        ),
        _fc(
            "operating_leverage_yoy",
            pl.Float64,
            "multiple",
            "derived.financial_ttm",
            "operating_leverage_yoy",
            optional=True,
        ),
        _fc(
            "earnings_smoothness_8q",
            pl.Float64,
            "multiple",
            "derived.financial_ttm",
            "earnings_smoothness_8q",
            optional=True,
        ),
        _fc(
            "growth_stability_8q",
            pl.Float64,
            "multiple",
            "derived.financial_ttm",
            "growth_stability_8q",
            optional=True,
        ),
    ),
    # 23. fin_earnings_events
    "fin_earnings_events": (
        _iid(),
        _fc(
            "event_type",
            pl.String,
            "enum",
            "derived.earnings_events",
            "event_type",
            nullable=False,
        ),
        _fc(
            "period_end_date",
            pl.Date,
            "date",
            "tushare.earnings_events",
            "end_date",
            nullable=False,
        ),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.earnings_events",
            "ann_date",
            nullable=False,
        ),
        *_event_lifecycle_fields("derived.earnings_events", include_stage=True),
        _fc(
            "update_flag",
            pl.Int64,
            "count",
            "tushare.earnings_events",
            "update_flag",
            nullable=False,
            optional=True,
        ),
        _fc(
            "forecast_type",
            pl.String,
            "enum",
            "tushare.forecast_vip",
            "type",
            optional=True,
        ),
        _fc(
            "first_ann_date",
            pl.Date,
            "date",
            "tushare.forecast_vip",
            "first_ann_date",
            optional=True,
        ),
        _fc(
            "net_profit_yoy_min",
            pl.Float64,
            "decimal_rate",
            "tushare.forecast_vip",
            "p_change_min",
            0.01,
        ),
        _fc(
            "net_profit_yoy_max",
            pl.Float64,
            "decimal_rate",
            "tushare.forecast_vip",
            "p_change_max",
            0.01,
        ),
        _fc(
            "net_profit_min",
            pl.Float64,
            "currency_cny",
            "tushare.forecast_vip",
            "net_profit_min",
            10_000.0,
        ),
        _fc(
            "net_profit_max",
            pl.Float64,
            "currency_cny",
            "tushare.forecast_vip",
            "net_profit_max",
            10_000.0,
        ),
        _fc(
            "prior_year_net_profit_parent",
            pl.Float64,
            "currency_cny",
            "tushare.forecast_vip",
            "last_parent_net",
            10_000.0,
            optional=True,
        ),
        _fc(
            "total_revenue",
            pl.Float64,
            "currency_cny",
            "tushare.express_vip",
            "revenue",
        ),
        _fc(
            "net_profit_parent",
            pl.Float64,
            "currency_cny",
            "tushare.express_vip",
            "n_income",
        ),
        _fc(
            "is_audit",
            pl.Boolean,
            "boolean",
            "tushare.express_vip",
            "is_audit",
            optional=True,
        ),
        _fc(
            "audit_result",
            pl.String,
            "text",
            "tushare.fina_audit_vip",
            "audit_result",
            optional=True,
        ),
        _fc(
            "audit_agency",
            pl.String,
            "text",
            "tushare.fina_audit_vip",
            "audit_agency",
            optional=True,
        ),
        _fc(
            "audit_fees",
            pl.Float64,
            "currency_cny",
            "tushare.fina_audit_vip",
            "audit_fees",
            optional=True,
        ),
        _fc(
            "pre_date",
            pl.Date,
            "date",
            "tushare.disclosure_date",
            "pre_date",
            optional=True,
        ),
        _fc(
            "actual_date",
            pl.Date,
            "date",
            "tushare.disclosure_date",
            "actual_date",
            optional=True,
        ),
        _fc(
            "modify_date",
            pl.String,
            "text",
            "tushare.disclosure_date",
            "modify_date",
            optional=True,
        ),
        _fc("summary", pl.String, "text", "tushare.earnings_events", "summary"),
    ),
    # 24. corp_dividend_events
    "corp_dividend_events": (
        _iid(),
        _fc(
            "ann_date", pl.Date, "date", "tushare.dividend", "ann_date", nullable=False
        ),
        *_event_lifecycle_fields("derived.dividend"),
        _fc(
            "imp_ann_date",
            pl.Date,
            "date",
            "tushare.dividend",
            "imp_ann_date",
            optional=True,
        ),
        _fc("ex_date", pl.Date, "date", "tushare.dividend", "ex_date"),
        _fc(
            "period_end_date",
            pl.Date,
            "date",
            "tushare.dividend",
            "end_date",
            optional=True,
        ),
        _fc(
            "base_date", pl.Date, "date", "tushare.dividend", "base_date", optional=True
        ),
        _fc("record_date", pl.Date, "date", "tushare.dividend", "record_date"),
        _fc("pay_date", pl.Date, "date", "tushare.dividend", "pay_date"),
        _fc(
            "cash_div_per_share_pretax",
            pl.Float64,
            "price_cny",
            "tushare.dividend",
            "cash_div_tax",
        ),
        _fc(
            "stock_div_per_share", pl.Float64, "multiple", "tushare.dividend", "stk_div"
        ),
        _fc(
            "bonus_share_ratio",
            pl.Float64,
            "multiple",
            "tushare.dividend",
            "stk_bo_rate",
            optional=True,
        ),
        _fc(
            "transfer_share_ratio",
            pl.Float64,
            "multiple",
            "tushare.dividend",
            "stk_co_rate",
            optional=True,
        ),
        _fc(
            "base_shares",
            pl.Float64,
            "shares",
            "tushare.dividend",
            "base_share",
            10_000.0,
            optional=True,
        ),
        _fc(
            "share_listing_date",
            pl.Date,
            "date",
            "tushare.dividend",
            "div_listdate",
            optional=True,
        ),
        _fc("stage", pl.String, "enum", "tushare.dividend", "div_proc"),
        _fc(
            "update_flag",
            pl.String,
            "text",
            "tushare.dividend",
            "update_flag",
            optional=True,
        ),
        _fc(
            "terms_hash",
            pl.String,
            "text",
            "derived.dividend",
            "terms_hash",
            nullable=False,
            optional=True,
        ),
    ),
    # 25. corp_repurchase_events
    "corp_repurchase_events": (
        _iid(),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.repurchase",
            "ann_date",
            nullable=False,
        ),
        *_event_lifecycle_fields("derived.repurchase"),
        _fc("cutoff_date", pl.Date, "date", "tushare.repurchase", "end_date"),
        _fc("expiration_date", pl.Date, "date", "tushare.repurchase", "exp_date"),
        _fc("stage", pl.String, "enum", "tushare.repurchase", "proc", nullable=False),
        _fc("repurchased_shares", pl.Float64, "shares", "tushare.repurchase", "vol"),
        _fc("amount", pl.Float64, "currency_cny", "tushare.repurchase", "amount"),
        _fc(
            "max_price_limit",
            pl.Float64,
            "price_cny",
            "tushare.repurchase",
            "high_limit",
            optional=True,
        ),
        _fc(
            "min_price_limit",
            pl.Float64,
            "price_cny",
            "tushare.repurchase",
            "low_limit",
            optional=True,
        ),
    ),
    # 26. corp_share_unlock_events
    "corp_share_unlock_events": (
        _iid(),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.share_float",
            "ann_date",
            nullable=False,
        ),
        *_event_lifecycle_fields("derived.share_float"),
        _fc(
            "unlock_date",
            pl.Date,
            "date",
            "tushare.share_float",
            "float_date",
            nullable=False,
        ),
        _fc(
            "unlock_shares",
            pl.Float64,
            "shares",
            "tushare.share_float",
            "float_share",
            10_000.0,
        ),
        _fc(
            "unlock_share_ratio",
            pl.Float64,
            "decimal_rate",
            "tushare.share_float",
            "float_ratio",
            0.01,
        ),
        _fc("holder_name", pl.String, "text", "tushare.share_float", "holder_name"),
        _fc("share_type", pl.String, "text", "tushare.share_float", "share_type"),
    ),
    # 27. corp_insider_trade_events
    "corp_insider_trade_events": (
        _iid(),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.stk_holdertrade",
            "ann_date",
            nullable=False,
        ),
        *_event_lifecycle_fields("derived.stk_holdertrade", include_stage=True),
        _fc(
            "holder_name",
            pl.String,
            "text",
            "tushare.stk_holdertrade",
            "holder_name",
            nullable=False,
        ),
        _fc("holder_type", pl.String, "enum", "tushare.stk_holdertrade", "holder_type"),
        _fc(
            "trade_direction",
            pl.String,
            "enum",
            "tushare.stk_holdertrade",
            "in_de",
            nullable=False,
            allowed=_TRADE_DIRECTION_ENUM,
        ),
        _fc(
            "change_shares",
            pl.Float64,
            "shares",
            "tushare.stk_holdertrade",
            "change_vol",
        ),
        _fc(
            "change_ratio",
            pl.Float64,
            "decimal_rate",
            "tushare.stk_holdertrade",
            "change_ratio",
            0.01,
        ),
        _fc(
            "post_trade_shares",
            pl.Float64,
            "shares",
            "tushare.stk_holdertrade",
            "after_share",
        ),
        _fc(
            "post_trade_holding_ratio",
            pl.Float64,
            "decimal_rate",
            "tushare.stk_holdertrade",
            "after_ratio",
            0.01,
        ),
        _fc(
            "avg_price", pl.Float64, "price_cny", "tushare.stk_holdertrade", "avg_price"
        ),
        _fc(
            "begin_date",
            pl.Date,
            "date",
            "tushare.stk_holdertrade",
            "begin_date",
            optional=True,
        ),
        _fc(
            "close_date",
            pl.Date,
            "date",
            "tushare.stk_holdertrade",
            "close_date",
            nullable=False,
        ),
    ),
    # 28. corp_holder_count_events
    "corp_holder_count_events": (
        _iid(),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.stk_holdernumber",
            "ann_date",
            nullable=False,
        ),
        *_event_lifecycle_fields("derived.stk_holdernumber"),
        _fc(
            "record_date",
            pl.Date,
            "date",
            "tushare.stk_holdernumber",
            "end_date",
            nullable=False,
        ),
        _fc(
            "holder_count",
            pl.Int64,
            "count",
            "tushare.stk_holdernumber",
            "holder_num",
            nullable=False,
        ),
    ),
    # 29. corp_equity_pledge_weekly
    "corp_equity_pledge_weekly": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.pledge_stat",
            "end_date",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.pledge_stat",
            "available_date",
            nullable=False,
        ),
        _fc(
            "pledge_count",
            pl.Int64,
            "count",
            "tushare.pledge_stat",
            "pledge_count",
            optional=True,
        ),
        _fc(
            "unrestricted_pledged_shares",
            pl.Float64,
            "shares",
            "tushare.pledge_stat",
            "unrest_pledge",
            10_000.0,
            optional=True,
        ),
        _fc(
            "restricted_pledged_shares",
            pl.Float64,
            "shares",
            "tushare.pledge_stat",
            "rest_pledge",
            10_000.0,
            optional=True,
        ),
        _fc(
            "pledge_ratio",
            pl.Float64,
            "decimal_rate",
            "tushare.pledge_stat",
            "pledge_ratio",
            0.01,
        ),
    ),
    # 30. ref_industry_intervals
    "ref_industry_intervals": (
        _fc(
            "taxonomy",
            pl.String,
            "enum",
            "derived.index_member_all",
            "taxonomy",
            nullable=False,
            allowed=_INDUSTRY_TAXONOMY_ENUM,
        ),
        _iid(),
        _fc(
            "l1_code",
            pl.String,
            "code",
            "tushare.index_member_all",
            "l1_code",
            nullable=False,
        ),
        _fc(
            "l2_code",
            pl.String,
            "code",
            "tushare.index_member_all",
            "l2_code",
            optional=True,
        ),
        _fc(
            "l3_code",
            pl.String,
            "code",
            "tushare.index_member_all",
            "l3_code",
            optional=True,
        ),
        *_interval_boundary_fields("tushare.index_member_all"),
    ),
    # 31. ref_security_status_intervals
    "ref_security_status_intervals": (
        _iid(),
        _fc(
            "historical_name",
            pl.String,
            "text",
            "tushare.namechange",
            "name",
            optional=True,
        ),
        _fc(
            "is_st", pl.Boolean, "boolean", "tushare.stock_st", "is_st", nullable=False
        ),
        _fc(
            "status_reason",
            pl.String,
            "text",
            "tushare.namechange",
            "change_reason",
            optional=True,
        ),
        *_interval_boundary_fields("derived.security_status"),
    ),
    # 32. ref_margin_eligibility_intervals
    "ref_margin_eligibility_intervals": (
        _iid(),
        _fc(
            "is_margin_buy_eligible",
            pl.Boolean,
            "boolean",
            "tushare.margin_secs",
            "is_margin_buy_eligible",
            nullable=False,
        ),
        _fc(
            "is_short_sell_eligible",
            pl.Boolean,
            "boolean",
            "tushare.margin_secs",
            "is_short_sell_eligible",
            nullable=False,
        ),
        *_interval_boundary_fields("tushare.margin_secs"),
    ),
    # 33. macro_us_indicator_vintages
    "macro_us_indicator_vintages": (
        _fc(
            "indicator_code",
            pl.String,
            "code",
            "derived.fred",
            "indicator_code",
            nullable=False,
        ),
        _fc(
            "series_id",
            pl.String,
            "code",
            "fred.observations",
            "series_id",
            nullable=False,
        ),
        _fc("obs_date", pl.Date, "date", "fred.observations", "date", nullable=False),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.fred",
            "available_date",
            nullable=False,
        ),
        _fc(
            "realtime_start",
            pl.Date,
            "date",
            "fred.observations",
            "realtime_start",
            nullable=False,
        ),
        _fc("value", pl.Float64, "decimal_rate", "fred.observations", "value"),
        _fc("is_pit_revised", pl.Boolean, "boolean", "derived.fred", "is_pit_revised"),
        _fc("frequency", pl.String, "enum", "derived.fred", "frequency"),
        _fc("unit", pl.String, "text", "derived.fred", "unit"),
    ),
    # 34. macro_cn_indicator_vintages
    "macro_cn_indicator_vintages": (
        _fc(
            "indicator_code",
            pl.String,
            "code",
            "derived.cn_macro",
            "indicator_code",
            nullable=False,
        ),
        _fc(
            "obs_date", pl.Date, "date", "tushare.cn_macro", "obs_date", nullable=False
        ),
        _fc(
            "period_end_date",
            pl.Date,
            "date",
            "derived.cn_macro",
            "period_end_date",
            optional=True,
        ),
        _fc(
            "ann_date",
            pl.Date,
            "date",
            "tushare.cn_schedule",
            "ann_date",
            optional=True,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "tushare.cn_schedule",
            "available_date",
            nullable=False,
        ),
        _fc(
            "value",
            pl.Float64,
            "decimal_rate",
            "tushare.cn_macro",
            "value",
            nullable=False,
        ),
        _fc("frequency", pl.String, "enum", "derived.cn_macro", "frequency"),
        _fc("unit", pl.String, "text", "derived.cn_macro", "unit", optional=True),
    ),
    # 35. crypto_bar_daily (strictly BTCUSDT / ETHUSDT / SOLUSDT via Binance Vision)
    "crypto_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "binance.klines",
            "open_time",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.crypto_bar_daily",
            "available_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "price_native", "binance.klines", "open"),
        _fc("high", pl.Float64, "price_native", "binance.klines", "high"),
        _fc("low", pl.Float64, "price_native", "binance.klines", "low"),
        _fc("close", pl.Float64, "price_native", "binance.klines", "close"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_native",
            "derived.crypto_bar_daily",
            "pre_close",
            optional=True,
        ),
        _fc("volume", pl.Float64, "shares", "binance.klines", "volume"),
        _fc(
            "quote_amount",
            pl.Float64,
            "price_native",
            "binance.klines",
            "quote_asset_volume",
        ),
        _fc(
            "trade_count",
            pl.Int64,
            "count",
            "binance.klines",
            "number_of_trades",
        ),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "derived.crypto_bar_daily",
            "change_rate",
        ),
    ),
    # 36. fut_global_bar_daily (ES/NQ/YM/GC/SI/HG/CL/BZ via Yahoo Finance v8)
    "fut_global_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "yahoo.chart",
            "timestamp",
            nullable=False,
        ),
        _fc(
            "available_date",
            pl.Date,
            "date",
            "derived.fut_global_bar_daily",
            "available_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "price_native", "yahoo.chart", "open"),
        _fc("high", pl.Float64, "price_native", "yahoo.chart", "high"),
        _fc("low", pl.Float64, "price_native", "yahoo.chart", "low"),
        _fc("close", pl.Float64, "price_native", "yahoo.chart", "close"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_native",
            "derived.fut_global_bar_daily",
            "pre_close",
            optional=True,
        ),
        _fc("volume", pl.Float64, "shares", "yahoo.chart", "volume", optional=True),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "derived.fut_global_bar_daily",
            "change_rate",
        ),
    ),
    # 37. fut_cn_bar_daily (IF/IH/IC/IM + AU/AG/CU/SC/RB/I via Tushare fut_daily)
    "fut_cn_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.fut_daily",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "dominant_contract",
            pl.String,
            "code",
            "tushare.fut_mapping",
            "mapping_ts_code",
            optional=True,
        ),
        _fc("open", pl.Float64, "price_cny", "tushare.fut_daily", "open"),
        _fc("high", pl.Float64, "price_cny", "tushare.fut_daily", "high"),
        _fc("low", pl.Float64, "price_cny", "tushare.fut_daily", "low"),
        _fc("close", pl.Float64, "price_cny", "tushare.fut_daily", "close"),
        _fc("settle", pl.Float64, "price_cny", "tushare.fut_daily", "settle"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_cny",
            "tushare.fut_daily",
            "pre_close",
            optional=True,
        ),
        _fc(
            "pre_settle",
            pl.Float64,
            "price_cny",
            "tushare.fut_daily",
            "pre_settle",
            optional=True,
        ),
        _fc("volume", pl.Float64, "shares", "tushare.fut_daily", "vol"),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.fut_daily",
            "amount",
            10_000.0,
            optional=True,
        ),
        _fc("open_interest", pl.Float64, "shares", "tushare.fut_daily", "oi"),
        _fc(
            "change_rate",
            pl.Float64,
            "decimal_rate",
            "derived.fut_cn_bar_daily",
            "change_rate",
        ),
        _fc(
            "is_roll_day",
            pl.Boolean,
            "boolean",
            "derived.fut_cn_bar_daily",
            "is_roll_day",
            optional=True,
        ),
    ),
    # 38. cb_bar_daily (Convertible Bond daily OHLC, valuation & causal cb_call)
    "cb_bar_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.cb_daily",
            "trade_date",
            nullable=False,
        ),
        _fc("open", pl.Float64, "price_cny", "tushare.cb_daily", "open"),
        _fc("high", pl.Float64, "price_cny", "tushare.cb_daily", "high"),
        _fc("low", pl.Float64, "price_cny", "tushare.cb_daily", "low"),
        _fc("close", pl.Float64, "price_cny", "tushare.cb_daily", "close"),
        _fc(
            "pre_close",
            pl.Float64,
            "price_cny",
            "tushare.cb_daily",
            "pre_close",
            optional=True,
        ),
        _fc(
            "volume",
            pl.Float64,
            "shares",
            "tushare.cb_daily",
            "vol",
            10.0,
            optional=True,
        ),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.cb_daily",
            "amount",
            10_000.0,
            optional=True,
        ),
        _fc(
            "current_convert_price",
            pl.Float64,
            "price_cny",
            "tushare.cb_price_chg",
            "convertprice_aft",
            optional=True,
        ),
        _fc(
            "conversion_value",
            pl.Float64,
            "price_cny",
            "tushare.cb_daily",
            "cb_value",
            optional=True,
        ),
        _fc(
            "conversion_premium_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.cb_daily",
            "cb_over_rate",
            0.01,
            optional=True,
        ),
        _fc(
            "pure_bond_value",
            pl.Float64,
            "price_cny",
            "tushare.cb_daily",
            "bond_value",
            optional=True,
        ),
        _fc(
            "pure_bond_premium_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.cb_daily",
            "bond_over_rate",
            0.01,
            optional=True,
        ),
        _fc(
            "active_call_waiver_until",
            pl.Date,
            "date",
            "tushare.cb_call",
            "rem_end_date",
            optional=True,
        ),
        _fc(
            "call_status",
            pl.String,
            "enum",
            "tushare.cb_call",
            "is_call",
            allowed=frozenset({"none", "waived", "announced", "executed"}),
            optional=True,
        ),
    ),
    # 39. rate_exchange_repo_daily (SSE 204001.SH GC001 & SZSE 131810.SZ R-001)
    "rate_exchange_repo_daily": (
        _iid(),
        _fc(
            "trade_date",
            pl.Date,
            "date",
            "tushare.repo_daily",
            "trade_date",
            nullable=False,
        ),
        _fc(
            "open_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "open",
            0.01,
            optional=True,
        ),
        _fc(
            "high_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "high",
            0.01,
            optional=True,
        ),
        _fc(
            "low_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "low",
            0.01,
            optional=True,
        ),
        _fc(
            "close_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "close",
            0.01,
        ),
        _fc(
            "pre_close_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "pre_close",
            0.01,
            optional=True,
        ),
        _fc(
            "weighted_avg_rate",
            pl.Float64,
            "decimal_rate",
            "tushare.repo_daily",
            "weight",
            0.01,
        ),
        _fc(
            "volume",
            pl.Float64,
            "shares",
            "tushare.repo_daily",
            "num",
            optional=True,
        ),
        _fc(
            "amount",
            pl.Float64,
            "currency_cny",
            "tushare.repo_daily",
            "amount",
            10_000.0,
            optional=True,
        ),
    ),
}


def get_lake_field_contracts(dataset_key: str) -> tuple[LakeFieldContract, ...]:
    """Return ordered declarative ``LakeFieldContract`` tuple for ``dataset_key``."""
    contracts = LAKE_FIELD_CONTRACTS.get(dataset_key)
    if contracts is None:
        msg = f"No LakeFieldContract registered for {dataset_key!r}"
        raise KeyError(msg)
    return contracts


def get_lake_field_contract(dataset_key: str, column_name: str) -> LakeFieldContract:
    """Return the ``LakeFieldContract`` for one canonical column or raise KeyError."""
    for contract in get_lake_field_contracts(dataset_key):
        if contract.canonical_name == column_name:
            return contract
    msg = f"No LakeFieldContract registered for {dataset_key!r}.{column_name!r}"
    raise KeyError(msg)


def build_parquet_lineage_metadata(dataset_key: str) -> dict[str, str]:
    """Build deterministic Parquet footer metadata embedding all field contracts."""
    contracts = get_lake_field_contracts(dataset_key)
    fields_payload = {c.canonical_name: c.to_metadata_dict() for c in contracts}
    encoded_fields = orjson.dumps(
        fields_payload,
        option=orjson.OPT_SORT_KEYS,
    ).decode("utf-8")
    return {
        PARQUET_METADATA_SCHEMA_VERSION_KEY: PARQUET_SCHEMA_VERSION,
        PARQUET_METADATA_DATASET_KEY: dataset_key,
        PARQUET_METADATA_FIELD_CONTRACTS_KEY: encoded_fields,
    }


def parse_parquet_lineage_metadata(
    raw_metadata: Mapping[str, str] | None,
) -> dict[str, dict[str, object]]:
    """Decode ``ditto.field_contracts`` from Parquet footer metadata."""
    if not raw_metadata:
        return {}
    encoded = raw_metadata.get(PARQUET_METADATA_FIELD_CONTRACTS_KEY)
    if not encoded:
        return {}
    try:
        parsed = orjson.loads(encoded)
    except orjson.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, object]] = {}
    for key, val in parsed.items():
        if isinstance(key, str) and isinstance(val, dict):
            out[key] = dict(val)
    return out


def validate_parquet_lineage_metadata(
    dataset_key: str,
    raw_metadata: Mapping[str, str] | None,
) -> list[str]:
    """Validate that a Parquet file carries complete canonical field lineage."""
    if not raw_metadata:
        return [f"{dataset_key}: missing Parquet lineage metadata"]
    errors: list[str] = []
    meta_ver = raw_metadata.get(PARQUET_METADATA_SCHEMA_VERSION_KEY)
    if meta_ver != PARQUET_SCHEMA_VERSION:
        errors.append(
            f"{dataset_key}: lineage metadata schema_version mismatch "
            f"(expected {PARQUET_SCHEMA_VERSION!r}, got {meta_ver!r})"
        )
    meta_ds = raw_metadata.get(PARQUET_METADATA_DATASET_KEY)
    if meta_ds != dataset_key:
        errors.append(
            f"{dataset_key}: lineage metadata dataset_key mismatch "
            f"(expected {dataset_key!r}, got {meta_ds!r})"
        )
    parsed = parse_parquet_lineage_metadata(raw_metadata)
    if not parsed:
        errors.append(f"{dataset_key}: missing or invalid ditto.field_contracts")
        return errors
    contracts = get_lake_field_contracts(dataset_key)
    for c in contracts:
        entry = parsed.get(c.canonical_name)
        if entry is None:
            errors.append(
                f"{dataset_key}: lineage metadata missing field {c.canonical_name!r}"
            )
            continue
        for req_key in ("vendor_endpoint", "vendor_field", "dimension"):
            val = entry.get(req_key)
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"{dataset_key}.{c.canonical_name}: missing lineage {req_key!r}"
                )
        scale_val = entry.get("vendor_scale")
        if not isinstance(scale_val, (int, float)) or float(scale_val) <= 0.0:
            errors.append(
                f"{dataset_key}.{c.canonical_name}: invalid lineage vendor_scale"
            )
    return errors
