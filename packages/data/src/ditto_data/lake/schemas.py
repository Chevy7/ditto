"""
Polars schemas and L1 pre-write validation for all 26 Tier 1 lake tables.

Physical unit invariants:
- Monetary amounts & market values -> RMB yuan (Float64)
- Share / unit quantities -> shares or fund units (Float64)
- Ratios, yields, returns, turnover -> decimal fraction (Float64, e.g. 0.052 = 5.2%)
- Identity -> stable ``instrument_id: Int64`` + ``ts_code: String``
"""

from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation
from typing import Final

import polars as pl

from ditto_data.lake.layout import get_lake_dataset_spec

__all__ = [
    "ENUM_ALLOWED_VALUES",
    "LAKE_SCHEMAS",
    "NULLABLE_PK_COLUMNS",
    "attach_dividend_terms_hash",
    "compute_dividend_terms_hash",
    "empty_lake_frame",
    "get_lake_schema",
    "validate_and_align_frame",
]


_DIVIDEND_TERMS_QUANT: Final[Decimal] = Decimal("0.000001")


def _canonical_decimal_token(value: object) -> str:
    if value is None:
        return "NULL"
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "NULL"
    if not dec.is_finite():
        return "NULL"
    return f"{dec.quantize(_DIVIDEND_TERMS_QUANT):.6f}"


def compute_dividend_terms_hash(
    cash_div_tax: object,
    stk_div: object,
    base_share: object,
) -> str:
    """
    Deterministic fixed-decimal hash for ``ref_dividend`` monetary/share terms.

    Replaces the 3 ``Float64`` columns in ``ref_dividend``'s composite PK
    (``local-214`` D2.5) to eliminate IEEE-754 floating-point anti-join drift.
    """
    canonical = "|".join(
        (
            _canonical_decimal_token(cash_div_tax),
            _canonical_decimal_token(stk_div),
            _canonical_decimal_token(base_share),
        )
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:16]


def attach_dividend_terms_hash(frame: pl.DataFrame) -> pl.DataFrame:
    """Populate deterministic ``terms_hash`` on ``ref_dividend`` frames."""
    if frame.is_empty():
        if "terms_hash" in frame.columns:
            return frame.with_columns(pl.col("terms_hash").cast(pl.String))
        return frame.with_columns(pl.lit(None, dtype=pl.String).alias("terms_hash"))
    has_existing = "terms_hash" in frame.columns
    hashes = [
        str(row["terms_hash"])
        if has_existing and row.get("terms_hash")
        else compute_dividend_terms_hash(
            row.get("cash_div_tax"),
            row.get("stk_div"),
            row.get("base_share"),
        )
        for row in frame.select(
            [
                col
                for col in ("terms_hash", "cash_div_tax", "stk_div", "base_share")
                if col in frame.columns
            ]
        ).iter_rows(named=True)
    ]
    return frame.with_columns(pl.Series("terms_hash", hashes, dtype=pl.String))


type SchemaMap = dict[str, pl.DataType | type[pl.DataType]]

LAKE_SCHEMAS: Final[dict[str, SchemaMap]] = {
    "equity_daily": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "board": pl.String,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "pre_close": pl.Float64,
        "volume": pl.Float64,
        "amount": pl.Float64,
        "adj_factor": pl.Float64,
        "up_limit": pl.Float64,
        "down_limit": pl.Float64,
        "limit_rule": pl.String,
        "limit_source": pl.String,
        "is_suspended": pl.Boolean,
        "suspend_timing": pl.String,
        "is_st": pl.Boolean,
        "is_limit_up": pl.Boolean,
        "is_limit_down": pl.Boolean,
        "is_one_word_limit": pl.Boolean,
        "adj_status": pl.String,
        "source": pl.String,
    },
    "equity_daily_basic": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "pe": pl.Float64,
        "pe_ttm": pl.Float64,
        "pb": pl.Float64,
        "ps": pl.Float64,
        "ps_ttm": pl.Float64,
        "dv_ratio": pl.Float64,
        "dv_ttm": pl.Float64,
        "total_mv": pl.Float64,
        "circ_mv": pl.Float64,
        "free_share": pl.Float64,
        "turnover_rate_f": pl.Float64,
        "volume_ratio": pl.Float64,
    },
    "equity_moneyflow": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "source_caliber": pl.String,
        "net_amount": pl.Float64,
        "buy_elg_amount": pl.Float64,
        "sell_elg_amount": pl.Float64,
        "buy_lg_amount": pl.Float64,
        "sell_lg_amount": pl.Float64,
        "buy_md_amount": pl.Float64,
        "sell_md_amount": pl.Float64,
        "buy_sm_amount": pl.Float64,
        "sell_sm_amount": pl.Float64,
        "net_amount_rate": pl.Float64,
    },
    "equity_cyq_perf": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "his_low": pl.Float64,
        "his_high": pl.Float64,
        "cost_5pct": pl.Float64,
        "cost_15pct": pl.Float64,
        "cost_50pct": pl.Float64,
        "cost_85pct": pl.Float64,
        "cost_95pct": pl.Float64,
        "weight_avg": pl.Float64,
        "winner_rate": pl.Float64,
    },
    "equity_financial_raw": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "end_date": pl.Date,
        "f_ann_date": pl.Date,
        "ann_date": pl.Date,
        "statement_type": pl.String,
        "report_type": pl.Int64,
        "update_flag": pl.Int64,
        "comp_type": pl.String,
        "end_type": pl.String,
        "total_revenue": pl.Float64,
        "oper_cost": pl.Float64,
        "operate_profit": pl.Float64,
        "n_income": pl.Float64,
        "basic_eps": pl.Float64,
        "rd_exp": pl.Float64,
        "total_share": pl.Float64,
        "total_assets": pl.Float64,
        "total_liab": pl.Float64,
        "total_hldr_eqy_exc_min_int": pl.Float64,
        "n_cashflow_act": pl.Float64,
        "c_pay_acq_const_fiolta": pl.Float64,
        "free_cashflow": pl.Float64,
    },
    "equity_financial_ttm": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "end_date": pl.Date,
        "f_ann_date": pl.Date,
        "ann_date": pl.Date,
        "available_date": pl.Date,
        "revenue_q": pl.Float64,
        "net_profit_q": pl.Float64,
        "revenue_ttm": pl.Float64,
        "net_profit_ttm": pl.Float64,
        "profit_dedt_ttm": pl.Float64,
        "roe_q": pl.Float64,
        "fcff_ttm": pl.Float64,
        "op_profit_q": pl.Float64,
        "op_profit_ttm": pl.Float64,
        "ocf_q": pl.Float64,
        "ocf_ttm": pl.Float64,
        "profit_dedt_q": pl.Float64,
        "fcff_q": pl.Float64,
        "eps_q": pl.Float64,
        "eps_ttm": pl.Float64,
        "total_assets": pl.Float64,
        "total_liab": pl.Float64,
        "total_equity": pl.Float64,
        "roe_ttm": pl.Float64,
        "roa_ttm": pl.Float64,
        "gross_margin": pl.Float64,
        "net_margin": pl.Float64,
        "debt_to_assets": pl.Float64,
        "current_ratio": pl.Float64,
        "bps": pl.Float64,
        "ocfps": pl.Float64,
        "revenue_yoy_q": pl.Float64,
        "net_profit_yoy_q": pl.Float64,
        "op_profit_yoy_q": pl.Float64,
        "profit_dedt_yoy_q": pl.Float64,
        "eps_yoy_q": pl.Float64,
        "roe_delta_yoy": pl.Float64,
        "roe_stability_8q": pl.Float64,
        "operating_leverage_yoy": pl.Float64,
        "earnings_smoothness_8q": pl.Float64,
        "growth_stability_8q": pl.Float64,
    },
    "equity_earnings_events": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "event_type": pl.String,
        "end_date": pl.Date,
        "ann_date": pl.Date,
        "update_flag": pl.Int64,
        "forecast_type": pl.String,
        "first_ann_date": pl.Date,
        "p_change_min": pl.Float64,
        "p_change_max": pl.Float64,
        "net_profit_min": pl.Float64,
        "net_profit_max": pl.Float64,
        "last_parent_net": pl.Float64,
        "revenue": pl.Float64,
        "n_income": pl.Float64,
        "is_audit": pl.Int64,
        "audit_result": pl.String,
        "audit_agency": pl.String,
        "audit_fees": pl.Float64,
        "pre_date": pl.Date,
        "actual_date": pl.Date,
        "modify_date": pl.String,
        "summary": pl.String,
    },
    "smart_limit_list": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "limit_type": pl.String,
        "close": pl.Float64,
        "pct_change": pl.Float64,
        "amount": pl.Float64,
        "limit_amount": pl.Float64,
        "fd_amount": pl.Float64,
        "first_time": pl.String,
        "last_time": pl.String,
        "open_times": pl.Int64,
        "up_stat": pl.String,
        "limit_times": pl.Int64,
        "turnover_ratio": pl.Float64,
    },
    "smart_top_list_inst": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "side": pl.String,
        "exalter": pl.String,
        "reason": pl.String,
        "buy_amount": pl.Float64,
        "sell_amount": pl.Float64,
        "net_buy_amount": pl.Float64,
    },
    "smart_industry_flow": {
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "industry": pl.String,
        "lead_stock": pl.String,
        "pct_change": pl.Float64,
        "company_num": pl.Int64,
        "net_buy_amount": pl.Float64,
        "net_sell_amount": pl.Float64,
        "net_amount": pl.Float64,
    },
    "smart_pledge_margin": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "record_type": pl.String,
        "margin_buy_balance": pl.Float64,
        "short_sell_balance": pl.Float64,
        "margin_buy_amount": pl.Float64,
        "margin_repay_amount": pl.Float64,
        "short_sell_volume": pl.Float64,
        "short_sell_balance_shares": pl.Float64,
        "total_margin_short_balance": pl.Float64,
        "pledge_ratio": pl.Float64,
        "pledge_count": pl.Int64,
        "unrestricted_pledged_shares": pl.Float64,
        "restricted_pledged_shares": pl.Float64,
        "total_shares": pl.Float64,
    },
    "smart_share_float": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "float_date": pl.Date,
        "float_share": pl.Float64,
        "float_ratio": pl.Float64,
        "holder_name": pl.String,
        "share_type": pl.String,
    },
    "smart_repurchase": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "end_date": pl.Date,
        "exp_date": pl.Date,
        "proc": pl.String,
        "vol": pl.Float64,
        "amount": pl.Float64,
        "high_limit": pl.Float64,
        "low_limit": pl.Float64,
    },
    "smart_holder_number": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "end_date": pl.Date,
        "holder_num": pl.Float64,
    },
    "smart_holder_trade": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "holder_name": pl.String,
        "holder_type": pl.String,
        "in_de": pl.String,
        "change_vol": pl.Float64,
        "change_ratio": pl.Float64,
        "after_share": pl.Float64,
        "after_ratio": pl.Float64,
        "avg_price": pl.Float64,
        "total_share": pl.Float64,
        "begin_date": pl.Date,
        "close_date": pl.Date,
        "cur_stage": pl.String,
    },
    "etf_daily": {
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "ts_code": pl.String,
        "etf_category": pl.String,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "pre_close": pl.Float64,
        "volume": pl.Float64,
        "amount": pl.Float64,
        "fund_adj": pl.Float64,
        "adj_status": pl.String,
        "unit_nav": pl.Float64,
        "accum_nav": pl.Float64,
        "nav_as_of_date": pl.Date,
        "nav_available_date": pl.Date,
        "nav_premium_rate": pl.Float64,
        "lagged_premium_rate": pl.Float64,
        "fund_share": pl.Float64,
        "share_as_of_date": pl.Date,
        "share_change_1d": pl.Float64,
        "est_net_flow_cny": pl.Float64,
        "settlement_cycle": pl.Int64,
        "limit_pct": pl.Float64,
        "up_limit": pl.Float64,
        "down_limit": pl.Float64,
        "limit_rule": pl.String,
        "limit_source": pl.String,
        "is_limit_up": pl.Boolean,
        "is_limit_down": pl.Boolean,
        "source": pl.String,
    },
    "etf_dividend": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "imp_ann_date": pl.Date,
        "base_date": pl.Date,
        "div_proc": pl.String,
        "ex_date": pl.Date,
        "record_date": pl.Date,
        "pay_date": pl.Date,
        "earpay_date": pl.Date,
        "net_ex_date": pl.Date,
        "div_cash": pl.Float64,
        "base_unit": pl.Float64,
        "ear_distr": pl.Float64,
        "ear_amount": pl.Float64,
        "account_date": pl.Date,
        "base_year": pl.String,
    },
    "index_daily": {
        "index_code": pl.String,
        "trade_date": pl.Date,
        "market": pl.String,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "pre_close": pl.Float64,
        "volume": pl.Float64,
        "amount": pl.Float64,
        "pct_change": pl.Float64,
    },
    "index_weights": {
        "index_code": pl.String,
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "obs_date": pl.Date,
        "weight": pl.Float64,
    },
    "index_valuation": {
        "index_code": pl.String,
        "trade_date": pl.Date,
        "total_mv": pl.Float64,
        "float_mv": pl.Float64,
        "pe": pl.Float64,
        "pe_ttm": pl.Float64,
        "pb": pl.Float64,
        "turnover_rate": pl.Float64,
        "turnover_rate_f": pl.Float64,
    },
    "index_futures_basis": {
        "trade_date": pl.Date,
        "product": pl.String,
        "ts_code": pl.String,
        "dominant_contract": pl.String,
        "spot_index_code": pl.String,
        "futures_close": pl.Float64,
        "futures_settle": pl.Float64,
        "pre_settle": pl.Float64,
        "spot_close": pl.Float64,
        "basis": pl.Float64,
        "basis_rate": pl.Float64,
        "annualized_basis_rate": pl.Float64,
        "days_to_expiry": pl.Int32,
        "is_roll_day": pl.Boolean,
        "volume": pl.Float64,
        "open_interest": pl.Float64,
    },
    "macro_us_fred": {
        "indicator_code": pl.String,
        "series_id": pl.String,
        "obs_date": pl.Date,
        "realtime_start": pl.Date,
        "realtime_end": pl.Date,
        "value": pl.Float64,
        "need_pit": pl.Boolean,
        "frequency": pl.String,
        "unit": pl.String,
    },
    "macro_cn_macro": {
        "indicator_code": pl.String,
        "obs_date": pl.Date,
        "period_end": pl.Date,
        "available_date": pl.Date,
        "value": pl.Float64,
        "frequency": pl.String,
        "unit": pl.String,
        "source": pl.String,
    },
    "macro_fx_commodity": {
        "symbol": pl.String,
        "trade_date": pl.Date,
        "category": pl.String,
        "close": pl.Float64,
        "pct_change": pl.Float64,
        "source": pl.String,
    },
    "ref_dividend": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "ann_date": pl.Date,
        "imp_ann_date": pl.Date,
        "ex_date": pl.Date,
        "end_date": pl.Date,
        "base_date": pl.Date,
        "record_date": pl.Date,
        "pay_date": pl.Date,
        "cash_div_tax": pl.Float64,
        "stk_div": pl.Float64,
        "stk_bo_rate": pl.Float64,
        "stk_co_rate": pl.Float64,
        "base_share": pl.Float64,
        "share_listing_date": pl.Date,
        "div_proc": pl.String,
        "update_flag": pl.String,
        "terms_hash": pl.String,
    },
    "ref_industry_member": {
        "instrument_id": pl.Int64,
        "ts_code": pl.String,
        "industry_code": pl.String,
        "industry_name": pl.String,
        "l1_code": pl.String,
        "l1_name": pl.String,
        "l2_code": pl.String,
        "l2_name": pl.String,
        "l3_code": pl.String,
        "l3_name": pl.String,
        "is_new": pl.Boolean,
        "effective_from": pl.Date,
        "effective_to": pl.Date,
    },
}


def get_lake_schema(dataset_key: str) -> SchemaMap:
    """Return canonical Polars schema for ``dataset_key`` or raise KeyError."""
    schema = LAKE_SCHEMAS.get(dataset_key)
    if schema is None:
        msg = f"No Tier 1 lake schema registered for {dataset_key!r}"
        raise KeyError(msg)
    return schema


def empty_lake_frame(dataset_key: str) -> pl.DataFrame:
    """Construct a zero-row Polars DataFrame with canonical column types."""
    return pl.DataFrame(schema=get_lake_schema(dataset_key))


# Enriched optional columns added in Phase 1B that may be absent from minimal
# callers and are filled with typed nulls during L1 schema alignment.
_OPTIONAL_LAKE_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "equity_daily": frozenset({"limit_source", "suspend_timing"}),
    "etf_daily": frozenset(
        {
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_limit_up",
            "is_limit_down",
        }
    ),
    "smart_holder_trade": frozenset({"begin_date", "cur_stage"}),
    "smart_limit_list": frozenset(
        {"fd_amount", "first_time", "last_time", "up_stat", "turnover_ratio"}
    ),
    "smart_repurchase": frozenset({"high_limit", "low_limit"}),
    "smart_pledge_margin": frozenset(
        {
            "margin_repay_amount",
            "short_sell_balance_shares",
            "total_margin_short_balance",
            "pledge_count",
            "unrestricted_pledged_shares",
            "restricted_pledged_shares",
        }
    ),
    "index_valuation": frozenset({"turnover_rate_f"}),
    "macro_cn_macro": frozenset({"unit"}),
    "etf_dividend": frozenset(
        {
            "imp_ann_date",
            "base_date",
            "div_proc",
            "earpay_date",
            "net_ex_date",
            "base_unit",
            "ear_distr",
            "ear_amount",
            "account_date",
            "base_year",
        }
    ),
    "index_futures_basis": frozenset(
        {"dominant_contract", "pre_settle", "days_to_expiry", "is_roll_day"}
    ),
    "ref_industry_member": frozenset(
        {"l1_code", "l1_name", "l2_code", "l2_name", "l3_code", "l3_name", "is_new"}
    ),
    "equity_financial_raw": frozenset(
        {
            "comp_type",
            "end_type",
            "oper_cost",
            "operate_profit",
            "basic_eps",
            "rd_exp",
            "total_share",
            "c_pay_acq_const_fiolta",
            "free_cashflow",
        }
    ),
    "equity_earnings_events": frozenset(
        {
            "update_flag",
            "forecast_type",
            "first_ann_date",
            "last_parent_net",
            "is_audit",
            "audit_result",
            "audit_agency",
            "audit_fees",
            "pre_date",
            "actual_date",
            "modify_date",
        }
    ),
    "ref_dividend": frozenset(
        {
            "imp_ann_date",
            "end_date",
            "base_date",
            "base_share",
            "update_flag",
            "stk_bo_rate",
            "stk_co_rate",
            "share_listing_date",
            "terms_hash",
        }
    ),
    "equity_financial_ttm": frozenset(
        {
            "op_profit_q",
            "op_profit_ttm",
            "ocf_q",
            "ocf_ttm",
            "profit_dedt_q",
            "fcff_q",
            "eps_q",
            "eps_ttm",
            "total_assets",
            "total_liab",
            "total_equity",
            "roe_ttm",
            "roa_ttm",
            "gross_margin",
            "net_margin",
            "debt_to_assets",
            "current_ratio",
            "bps",
            "ocfps",
            "revenue_yoy_q",
            "net_profit_yoy_q",
            "op_profit_yoy_q",
            "profit_dedt_yoy_q",
            "eps_yoy_q",
            "roe_delta_yoy",
            "roe_stability_8q",
            "operating_leverage_yoy",
            "earnings_smoothness_8q",
            "growth_stability_8q",
        }
    ),
}


NULLABLE_PK_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "equity_financial_raw": frozenset({"f_ann_date"}),
    "equity_financial_ttm": frozenset({"f_ann_date"}),
    "etf_dividend": frozenset({"ex_date", "div_proc"}),
    "ref_dividend": frozenset(
        {
            "imp_ann_date",
            "end_date",
            "base_date",
            "div_proc",
        }
    ),
    "smart_holder_trade": frozenset({"begin_date"}),
    "smart_repurchase": frozenset({"end_date", "exp_date"}),
    "smart_share_float": frozenset({"holder_name", "share_type"}),
}


ENUM_ALLOWED_VALUES: Final[dict[str, dict[str, frozenset[str]]]] = {
    "equity_daily": {
        "board": frozenset({"main", "chinext", "star", "bse"}),
        "adj_status": frozenset({"OK", "SUSPECT_JUMP", "MISSING"}),
    },
    "etf_daily": {
        "adj_status": frozenset({"OK", "SUSPECT_JUMP", "MISSING"}),
    },
    "equity_financial_raw": {
        "statement_type": frozenset({"income", "balance", "cashflow"}),
    },
    "smart_limit_list": {
        "limit_type": frozenset({"U", "D", "Z"}),
    },
    "smart_holder_trade": {
        "in_de": frozenset({"IN", "DE"}),
    },
}


def _validate_enum_domains(dataset_key: str, aligned: pl.DataFrame) -> None:
    enum_rules = ENUM_ALLOWED_VALUES.get(dataset_key)
    if not enum_rules:
        return
    for col_name, allowed_values in enum_rules.items():
        if col_name not in aligned.columns:
            continue
        non_null = aligned.get_column(col_name).drop_nulls()
        invalid = non_null.filter(~non_null.is_in(list(allowed_values)))
        if invalid.len() > 0:
            bad_samples = sorted({str(v) for v in invalid.head(5).to_list()})
            msg = (
                f"L1 DQ reject for {dataset_key!r}: column {col_name!r} "
                f"contains disallowed enum values {bad_samples} "
                f"(allowed: {sorted(allowed_values)})"
            )
            raise ValueError(msg)


def _validate_primary_keys(
    dataset_key: str,
    aligned: pl.DataFrame,
    pk_cols: list[str],
    *,
    allow_null_pk: bool,
) -> None:
    if not allow_null_pk:
        nullable_pk = NULLABLE_PK_COLUMNS.get(dataset_key, frozenset())
        for col in pk_cols:
            if col not in nullable_pk and aligned.get_column(col).null_count() > 0:
                msg = (
                    f"L1 DQ reject for {dataset_key!r}: primary key column "
                    + f"{col!r} contains null values"
                )
                raise ValueError(msg)
    unique_count = aligned.select(pk_cols).unique().height
    if unique_count != aligned.height:
        msg = (
            f"L1 DQ reject for {dataset_key!r}: duplicate primary key rows "
            + f"detected on {pk_cols} ({aligned.height - unique_count} duplicates)"
        )
        raise ValueError(msg)


def validate_and_align_frame(
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    allow_null_pk: bool = False,
) -> pl.DataFrame:
    """Validate L1 schema + strict casting + enum domains + PK uniqueness, and sort."""
    spec = get_lake_dataset_spec(dataset_key)
    schema = get_lake_schema(dataset_key)
    optional = _OPTIONAL_LAKE_COLUMNS.get(dataset_key, frozenset())

    missing = [
        col for col in schema if col not in frame.columns and col not in optional
    ]
    if missing:
        msg = f"L1 DQ reject for {dataset_key!r}: missing required columns {missing}"
        raise ValueError(msg)

    cast_exprs = [
        pl.col(name).cast(dtype, strict=True).alias(name)
        if name in frame.columns
        else pl.lit(None, dtype=dtype).alias(name)
        for name, dtype in schema.items()
    ]
    try:
        aligned = frame.select(cast_exprs)
    except (pl.exceptions.InvalidOperationError, pl.exceptions.ComputeError) as exc:
        msg = (
            f"L1 DQ reject for {dataset_key!r}: strict cast failed against "
            f"canonical schema ({exc})"
        )
        raise ValueError(msg) from exc

    if aligned.height > 0:
        if dataset_key == "ref_dividend":
            aligned = attach_dividend_terms_hash(aligned)
        elif dataset_key == "equity_financial_raw":
            aligned = aligned.with_columns(
                pl.col("report_type").fill_null(1).alias("report_type")
            )
        elif dataset_key == "equity_earnings_events":
            aligned = aligned.with_columns(
                pl.col("update_flag").fill_null(0).alias("update_flag")
            )
        elif dataset_key == "ref_industry_member":
            aligned = aligned.with_columns(
                pl.coalesce("l1_code", "industry_code").alias("l1_code"),
                pl.coalesce("l1_name", "industry_name").alias("l1_name"),
                pl.coalesce("l3_code", "industry_code").alias("l3_code"),
                pl.coalesce("l3_name", "industry_name").alias("l3_name"),
            )
        _validate_enum_domains(dataset_key, aligned)
        pk_cols = list(spec.primary_key_columns)
        _validate_primary_keys(
            dataset_key, aligned, pk_cols, allow_null_pk=allow_null_pk
        )

    return aligned.sort(list(spec.sort_columns), nulls_last=True)
