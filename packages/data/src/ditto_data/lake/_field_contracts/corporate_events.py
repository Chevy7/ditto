"""Corporate action and equity governance event field contracts (6 tables)."""

from __future__ import annotations

from typing import Final

import polars as pl

from ditto_data.lake._field_contracts.primitives import (
    TRADE_DIRECTION_ENUM as _TRADE_DIRECTION_ENUM,
)
from ditto_data.lake._field_contracts.primitives import (
    LakeFieldContract,
)
from ditto_data.lake._field_contracts.primitives import (
    event_lifecycle_fields as _event_lifecycle_fields,
)
from ditto_data.lake._field_contracts.primitives import (
    fc as _fc,
)
from ditto_data.lake._field_contracts.primitives import (
    iid as _iid,
)

__all__ = ["CORPORATE_EVENT_FIELD_CONTRACTS"]

CORPORATE_EVENT_FIELD_CONTRACTS: Final[dict[str, tuple[LakeFieldContract, ...]]] = {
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
}
