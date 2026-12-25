"""Data Layer v2 trading/fee InstrumentRules builders & bar transforms."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from functools import cache
from math import isfinite
from typing import Literal

import polars as pl
from ditto_backtest.errors import BacktestError
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    ExecutionInputConflict,
    cash_stock_board,
    stock_execution_bounds,
    stock_rule_history,
)
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_execution.reality.price_limits import compute_price_limit_bounds
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.etf_taxonomy import (
    etf_board_segment_label,
    resolve_etf_board_segment,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.microstructure import (
    DEFAULT_ETF_LIMIT_PCT,
    effective_list_bound,
    normalize_board,
    resolve_instrument_microstructure,
)
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    TradingRuleSet,
)

from ditto_application.processes.backtest_lake.lake_corporate_actions import _AdjMode

__all__ = [
    "attach_ordinary_rule_descriptions",
    "build_lake_etf_instrument_rules",
    "build_lake_instrument_rules",
    "build_lake_market_transform",
    "build_lake_mixed_instrument_rules",
    "ordinary_rule_description",
]

_EXCHANGE_TO_MIC: dict[str, str] = {
    "SSE": "XSHG",
    "SZSE": "XSHE",
    "BSE": "XBSE",
    "XSHG": "XSHG",
    "XSHE": "XSHE",
    "XBSE": "XBSE",
}

_SSE_ETF_CLOSING_AUCTION_DATE = "2026-07-06"
_ONE_WORD_TOL = 1e-9


def _etf_limit_expr(pre_close: pl.Expr, ratio: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    def half_up(scaled: pl.Expr) -> pl.Expr:
        return (((scaled * 1000.0).round(6) + 0.5).floor() / 1000.0).round(3)

    return half_up(pre_close * (1.0 + ratio)), half_up(pre_close * (1.0 - ratio))


def _asset_bar_expressions(
    frame: pl.DataFrame, *, asset_class: Literal["stock", "etf"]
) -> list[pl.Expr]:
    cols = set(frame.columns)
    if asset_class == "stock":
        return [
            pl.col("is_suspended").cast(pl.Boolean).fill_null(False)
            if "is_suspended" in cols
            else pl.lit(False).alias("is_suspended"),
            pl.col("is_st").cast(pl.Boolean).fill_null(False)
            if "is_st" in cols
            else pl.lit(False).alias("is_st"),
        ]
    exprs: list[pl.Expr] = []
    if "is_suspended" not in cols:
        exprs.append(pl.lit(False).alias("is_suspended"))
    if "price_limit_rate" in cols:
        limit_up, limit_down = _etf_limit_expr(
            pl.col("pre_close"),
            pl.col("price_limit_rate").fill_null(DEFAULT_ETF_LIMIT_PCT),
        )
        if "limit_up" not in cols:
            up_expr = (
                pl.coalesce([pl.col("up_limit"), limit_up])
                if "up_limit" in cols
                else limit_up
            )
            exprs.append(up_expr.alias("limit_up"))
        if "limit_down" not in cols:
            down_expr = (
                pl.coalesce([pl.col("down_limit"), limit_down])
                if "down_limit" in cols
                else limit_down
            )
            exprs.append(down_expr.alias("limit_down"))
    return exprs


def _scale_hfq_limits(frame: pl.DataFrame, *, adj: _AdjMode) -> pl.DataFrame:
    """Keep price limits in the same HFQ coordinate space as adjusted OHLC."""
    if frame.is_empty() or adj != "hfq":
        return frame
    factor_col = (
        "adjustment_adj_factor"
        if "adjustment_adj_factor" in frame.columns
        else ("adj_factor" if "adj_factor" in frame.columns else None)
    )
    if factor_col is None:
        return frame
    exprs = [
        (pl.col(col) * pl.col(factor_col)).alias(col)
        for col in ("up_limit", "down_limit", "limit_up", "limit_down")
        if col in frame.columns
    ]
    return frame.with_columns(exprs) if exprs else frame


def _fail_closed_vol_price_expr(
    ecols: set[str],
    *,
    already_adjusted: bool,
) -> pl.Expr:
    factor_col = "adj_factor" if "adj_factor" in ecols else None
    if already_adjusted or factor_col is None:
        return pl.col("close").cast(pl.Float64)
    raw_f = pl.col(factor_col).cast(pl.Float64, strict=False)
    f_ok = raw_f.is_not_null() & (raw_f > 0.0)
    if "adj_status" in ecols:
        f_ok = f_ok & (
            ~pl.col("adj_status")
            .cast(pl.String)
            .fill_null("")
            .is_in(["MISSING", "SUSPECT_JUMP"])
        )
    return pl.when(f_ok).then(pl.col("close").cast(pl.Float64) * raw_f).otherwise(None)


def _limit_alias_exprs(
    cols: set[str], asset_class: Literal["stock", "etf"]
) -> list[pl.Expr]:
    if asset_class == "etf" and "price_limit_rate" in cols:
        return []
    exprs: list[pl.Expr] = []
    if "up_limit" in cols and "limit_up" not in cols:
        exprs.append(pl.col("up_limit").alias("limit_up"))
    if "down_limit" in cols and "limit_down" not in cols:
        exprs.append(pl.col("down_limit").alias("limit_down"))
    return exprs


def _enrich_bar_frame(
    frame: pl.DataFrame,
    *,
    asset_class: Literal["stock", "etf"],
    version_id: str,
    already_adjusted: bool = False,
) -> pl.DataFrame:
    cols = set(frame.columns)
    extras: list[pl.Expr] = [
        pl.lit(version_id).alias("source_snapshot_id"),
        pl.lit(version_id).alias("adjustment_source_snapshot_id"),
    ]
    if "is_valuation_only" not in cols:
        extras.append(pl.lit(False).alias("is_valuation_only"))
    if "knowledge_date" not in cols:
        extras.append(pl.col("trade_date").alias("knowledge_date"))
    if "valuation_date" not in cols:
        extras.append(pl.col("trade_date").alias("valuation_date"))
    extras.extend(_limit_alias_exprs(cols, asset_class))
    extras.extend(_asset_bar_expressions(frame, asset_class=asset_class))
    enriched = frame.with_columns(extras).sort(["instrument_id", "trade_date"])

    micro: list[pl.Expr] = []
    ecols = set(enriched.columns)
    if "vwap" not in ecols and {"amount", "volume", "close"}.issubset(ecols):
        micro.append(
            pl.when((pl.col("volume") > 0) & (pl.col("amount") > 0))
            .then(pl.col("amount").cast(pl.Float64) / pl.col("volume").cast(pl.Float64))
            .otherwise(pl.col("close").cast(pl.Float64))
            .alias("vwap")
        )
    if "adv_20d" not in ecols and "amount" in ecols:
        micro.append(
            pl.col("amount")
            .cast(pl.Float64)
            .rolling_mean(window_size=20, min_samples=1)
            .shift(1)
            .over("instrument_id")
            .alias("adv_20d")
        )
    if "volatility_20d" not in ecols and "close" in ecols:
        vol_price = _fail_closed_vol_price_expr(
            ecols, already_adjusted=already_adjusted
        )
        ret_expr = vol_price.pct_change().over("instrument_id")
        micro.append(
            ret_expr.rolling_std(window_size=20, min_samples=2)
            .shift(1)
            .over("instrument_id")
            .alias("volatility_20d")
        )
    limit_tol = 5e-4 if asset_class == "etf" else 1e-4
    at_up = (
        (pl.col("limit_up").is_not_null())
        & (pl.col("close").is_not_null())
        & (pl.col("close") >= pl.col("limit_up") - limit_tol)
        if "limit_up" in ecols and "close" in ecols
        else pl.lit(False)
    )
    at_down = (
        (pl.col("limit_down").is_not_null())
        & (pl.col("close").is_not_null())
        & (pl.col("close") <= pl.col("limit_down") + limit_tol)
        if "limit_down" in ecols and "close" in ecols
        else pl.lit(False)
    )
    if "is_limit_up" not in ecols and "close" in ecols:
        micro.append(at_up.fill_null(False).alias("is_limit_up"))
    if "is_limit_down" not in ecols and "close" in ecols:
        micro.append(at_down.fill_null(False).alias("is_limit_down"))
    if "is_one_word_limit" not in ecols and {"high", "low", "close"}.issubset(ecols):
        micro.append(
            (
                (pl.col("high") > 0)
                & ((pl.col("high") - pl.col("low")).abs() <= _ONE_WORD_TOL)
                & (at_up | at_down)
            )
            .fill_null(False)
            .alias("is_one_word_limit")
        )
    return enriched.with_columns(micro) if micro else enriched


def _etf_board_segment(raw_category: str | None) -> str:
    return resolve_etf_board_segment(raw_category)


def _dated_etf_rules_from_master(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    start: str,
    end: str,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]]:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    settlement_cycle = row.settlement_cycle if row.settlement_cycle is not None else 1
    limit_pct = row.price_limit_rate if row.price_limit_rate is not None else 0.10
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    effective_from = min(max("2014-01-01", list_str), start)
    definition = InstrumentDefinition(
        instrument_id=iid,
        asset_class="etf",
        exchange=mic,
        currency="CNY",
        tick_size=0.001,
        lot_size=100,
        multiplier=1.0,
        board_segment=_etf_board_segment(row.etf_category),
        lifecycle_state="normal",
        ipo_date=row.list_date.isoformat() if row.list_date else None,
        delisting_date=row.delist_date.isoformat() if row.delist_date else None,
    )
    is_sse = row.exchange in {"SSE", "XSHG"}
    epochs: list[tuple[str, bool]] = []
    if not is_sse:
        epochs.append((effective_from, True))
    elif end < _SSE_ETF_CLOSING_AUCTION_DATE:
        epochs.append((effective_from, False))
    elif effective_from >= _SSE_ETF_CLOSING_AUCTION_DATE:
        epochs.append((effective_from, True))
    else:
        epochs.append((effective_from, False))
        epochs.append((_SSE_ETF_CLOSING_AUCTION_DATE, True))
    trading_rules = [
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=epoch_start,
            settlement_cycle=settlement_cycle,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close")
            if closing
            else ("market", "limit"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00")
            if closing
            else ("09:15-09:25",),
            max_limit_order_quantity=1_000_000,
            max_market_order_quantity=1_000_000,
        )
        for epoch_start, closing in epochs
    ]
    fee_schedules = [
        FeeSchedule(
            instrument_id=iid,
            as_of_date=epoch_start,
            commission_rate=commission_rate,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        )
        for epoch_start, _ in epochs
    ]
    return definition, trading_rules, fee_schedules


def _fallback_stock_rules(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    effective_from: str,
    is_st: bool = False,
) -> InstrumentRules:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    board = (
        cash_stock_board("stock", row.exchange, row.ticker)
        or normalize_board(row.board)
        or "main"
    )
    micro = resolve_instrument_microstructure(
        asset_class="stock",
        board=board,
        ticker=row.ticker,
        exchange=row.exchange,
    )
    if micro.board == "bse":
        limit_pct = 0.30
    elif micro.board in {"star", "chinext"}:
        limit_pct = 0.20
    elif is_st:
        limit_pct = 0.05
    else:
        limit_pct = 0.10
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="stock",
            exchange=mic,
            currency="CNY",
            tick_size=float(micro.price_increment),
            lot_size=micro.buy_step_qty,
            multiplier=float(micro.contract_multiplier),
            board_segment=micro.board,
            lifecycle_state="normal",
            ipo_date=row.list_date.isoformat() if row.list_date else None,
            delisting_date=row.delist_date.isoformat() if row.delist_date else None,
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=effective_from,
            settlement_cycle=micro.settlement_days,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00"),
            min_order_quantity=micro.min_buy_qty,
            max_limit_order_quantity=100_000 if micro.board == "star" else 1_000_000,
            max_market_order_quantity=50_000 if micro.board == "star" else 1_000_000,
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date=effective_from,
            commission_rate=commission_rate,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
        ),
    )


def _etf_rules_for_row(
    row: InstrumentMasterRow,
    *,
    ref_frame: pl.DataFrame | None,
    period: tuple[str, str],
    trading_days: list[str],
    commission_rate: float,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]] | None:
    start, end = period
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    if list_str > end:
        return None
    iid = InstrumentId(row.instrument_id)
    delist_str = row.delist_date.isoformat() if row.delist_date else None
    if ref_frame is not None and trading_days and end >= "2014-01-01":
        listing = CashEquityListing(
            instrument_id=iid,
            ticker=row.ticker,
            asset_class="etf",
            exchange=row.exchange,
            list_date=list_str,
            delist_date=delist_str,
            par_value=row.par_value,
        )
        try:
            history = etf_rule_history(
                listing,
                facts=ref_frame.to_dicts(),
                commission_rate=commission_rate,
                start=max(start, list_str, "2014-01-01"),
                end=end,
                trading_days=trading_days,
            )
        except ValueError as exc:
            raise BacktestError(str(exc)) from exc
        return (
            history[0][0],
            [item[1] for item in history],
            [item[2] for item in history],
        )
    return _dated_etf_rules_from_master(
        row, commission_rate=commission_rate, start=start, end=end
    )


def _stock_rules_for_row(
    row: InstrumentMasterRow,
    *,
    st_map: Mapping[str, bool],
    period: tuple[str, str],
    trading_days: list[str],
    commission_rate: float,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]] | None:
    start, end = period
    iid = InstrumentId(row.instrument_id)
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    delist_str = row.delist_date.isoformat() if row.delist_date else None
    board = cash_stock_board("stock", row.exchange, row.ticker)
    if (
        board is not None
        and row.list_date is not None
        and trading_days
        and end >= "2014-01-01"
    ):
        first = effective_list_bound(list_str, row.exchange)
        if first > end:
            return None
        listing = CashEquityListing(
            instrument_id=iid,
            ticker=row.ticker,
            asset_class="stock",
            exchange=row.exchange,
            list_date=list_str,
            delist_date=delist_str,
            par_value=row.par_value,
        )
        try:
            history = stock_rule_history(
                listing,
                commission_rate=commission_rate,
                start=max(start, first, "2014-01-01"),
                end=end,
                trading_days=trading_days,
                risk_warning=st_map,
            )
        except ValueError:
            history = ()
        if history:
            return (
                history[0][0],
                [item[1] for item in history],
                [item[2] for item in history],
            )
    effective_from = min(max("2014-01-01", list_str), start)
    latest_st = st_map.get(max(st_map), False) if st_map else ("ST" in row.name.upper())
    defn, tr, fee = _fallback_stock_rules(
        row,
        commission_rate=commission_rate,
        effective_from=effective_from,
        is_st=latest_st,
    )
    return defn, [tr], [fee]


def build_lake_etf_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    etf_reference: pl.DataFrame | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` for ETFs using dated declarations."""
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    reference_by_id = (
        etf_reference.partition_by("instrument_id", as_dict=True)
        if etf_reference is not None and not etf_reference.is_empty()
        else {}
    )
    for row in instruments:
        built = _etf_rules_for_row(
            row,
            ref_frame=reference_by_id.get((row.instrument_id,)),
            period=(start, end),
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def build_lake_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    asset_class: Literal["stock", "etf"],
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    risk_warning_by_instrument: Mapping[int, Mapping[str, bool]] | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` from Tier 2 master and ST flags."""
    if asset_class == "etf":
        return build_lake_etf_instrument_rules(
            instruments,
            start=start,
            end=end,
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    st_lookup = risk_warning_by_instrument or {}
    for row in instruments:
        built = _stock_rules_for_row(
            row,
            st_map=st_lookup.get(row.instrument_id, {}),
            period=(start, end),
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def build_lake_mixed_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    etf_reference: pl.DataFrame | None = None,
    risk_warning_by_instrument: Mapping[int, Mapping[str, bool]] | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` for mixed stock and defensive ETF rosters."""
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    st_lookup = risk_warning_by_instrument or {}
    reference_by_id = (
        etf_reference.partition_by("instrument_id", as_dict=True)
        if etf_reference is not None and not etf_reference.is_empty()
        else {}
    )
    for row in instruments:
        if row.asset_class == "etf":
            built = _etf_rules_for_row(
                row,
                ref_frame=reference_by_id.get((row.instrument_id,)),
                period=(start, end),
                trading_days=trading_days,
                commission_rate=commission_rate,
            )
        else:
            built = _stock_rules_for_row(
                row,
                st_map=st_lookup.get(row.instrument_id, {}),
                period=(start, end),
                trading_days=trading_days,
                commission_rate=commission_rate,
            )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def _price_band_description(rules: InstrumentRules) -> str:
    definition, trading, _ = rules
    band = (
        "无日涨跌幅限制"
        if trading.price_limit_pct is None
        else f"涨跌幅 {trading.price_limit_pct:.0%}"
    )
    registration = (
        "2020-08-24" if definition.board_segment == "chinext" else "2023-04-10"
    )
    if trading.delisting_first_session:
        band = "退市整理期首日无日涨跌幅限制"
    elif trading.share_reform_rule:
        band = (
            "股改复牌首日无日涨跌幅限制"
            if trading.price_limit_pct is None
            else "未股改股票涨跌幅 5%"
        )
    elif (
        trading.price_limit_pct is None
        and normalize_board(definition.board_segment) not in {"star", "bse"}
        and (definition.ipo_date or "") < registration
    ):
        band = "上市首日申报价格范围"
    return band


def ordinary_rule_description(
    provider: InMemoryRuleProvider, instrument_id: int, day: str
) -> str | None:
    """Format human-readable rule description from the exact execution rule."""
    rule = provider.get_rules(day, [InstrumentId(instrument_id)]).get(
        InstrumentId(instrument_id)
    )
    if rule is None:
        return None
    definition, trading, _ = rule
    if definition.ipo_date is not None and day < definition.ipo_date:
        return None
    band = _price_band_description(rule)
    if "market" not in trading.order_types_supported:
        band += " · 不接受市价申报"
    if (
        definition.asset_class == "etf"
        and "market_on_close" not in trading.order_types_supported
    ):
        band += " · 无收盘集合竞价"
    if trading.max_daily_buy_quantity is not None:
        band += f" · 当日已买入及未撤销买单合计 ≤{trading.max_daily_buy_quantity} 股"
    unit = "股" if definition.asset_class == "stock" else "份"
    if trading.max_limit_order_quantity is not None:
        band += f" · 限价/收盘单笔 ≤{trading.max_limit_order_quantity} {unit}"
    if trading.max_market_order_quantity is not None:
        band += f" · 市价单笔 ≤{trading.max_market_order_quantity} {unit}"
    quantity = f"买入 {definition.lot_size} {unit}"
    if trading.min_order_quantity > definition.lot_size:
        quantity = (
            f"买卖 {trading.min_order_quantity} {unit}起"
            + f", 递增 {definition.lot_size} {unit}"
            + f"; 不足 {trading.min_order_quantity} {unit}仅可全部卖出"
        )
    category = etf_board_segment_label(definition.board_segment)
    suffix = (
        " · 规则依据 docs/evidence/star-rules-755.md"
        if definition.board_segment == "star"
        else (
            " · ETF 历史品类与规则声明已冻结" if definition.asset_class == "etf" else ""
        )
    )
    return (
        f"{definition.exchange}/{category}/{trading.as_of_date}"
        + f" · {band} · {quantity}"
        + f" · 报价 {definition.tick_size:g} 元 · T+{trading.settlement_cycle}"
        + suffix
    )


def attach_ordinary_rule_descriptions(
    provider: InMemoryRuleProvider, participation: pl.DataFrame
) -> pl.DataFrame:
    """Resolve wording at rule changes, then join to the dated participation grid."""
    rows = [
        (int(iid), day, ordinary_rule_description(provider, int(iid), day))
        for iid in participation["instrument_id"].unique().to_list()
        for day in provider.change_dates(InstrumentId(int(iid)))
    ]
    changes = (
        pl.DataFrame(
            rows,
            schema={
                "instrument_id": pl.Int64,
                "_rule_day": pl.String,
                "execution_rule": pl.String,
            },
            orient="row",
        )
        .with_columns(pl.col("_rule_day").str.to_date())
        .sort("_rule_day")
    )
    base = participation.drop("execution_rule", strict=False)
    return (
        base.with_columns(pl.col("trade_date").cast(pl.Date).alias("_rule_day"))
        .sort("_rule_day", maintain_order=True)
        .join_asof(changes, on="_rule_day", by="instrument_id", check_sortedness=False)
        .drop("_rule_day")
    )


def _dated_rule_lookup(
    provider: InMemoryRuleProvider,
) -> Callable[[InstrumentId, str], InstrumentRules | None]:
    change_dates = cache(provider.change_dates)

    @cache
    def version(iid: InstrumentId, effective: str) -> InstrumentRules | None:
        return provider.get_rules(effective, [iid]).get(iid)

    def lookup(iid: InstrumentId, day: str) -> InstrumentRules | None:
        dates = change_dates(iid)
        index = bisect_right(dates, day)
        return version(iid, dates[index - 1] if index else day)

    return lookup


def _apply_row_execution_rules(
    row: dict[str, object],
    rules: InstrumentRules,
) -> str | None:
    definition, rule, _ = rules
    if definition.asset_class == "stock":
        try:
            updates = stock_execution_bounds(row, rules)
        except ExecutionInputConflict as exc:
            row["limit_up"] = None
            row["limit_down"] = None
            if exc.reason == "unverified_price_limit":
                row["is_suspended"] = False
            return exc.reason
        row.update(updates)
        return None

    volume = row.get("volume")
    if isinstance(volume, (int, float)) and isfinite(volume) and volume <= 0:
        row["limit_up"] = None
        row["limit_down"] = None
        row["is_suspended"] = bool(
            row.get("is_valuation_only") is True and row.get("is_suspended") is True
        )
        return None
    previous = row.get("pre_close")
    if (
        rule.price_limit_pct is not None
        and isinstance(previous, (int, float))
        and isfinite(previous)
        and previous > 0
    ):
        row.update(
            compute_price_limit_bounds(
                float(previous),
                rule.price_limit_pct,
                tick_size=definition.tick_size,
            )
        )
    row["is_suspended"] = False
    return None


def build_lake_market_transform(
    provider: InMemoryRuleProvider,
    *,
    start_date: str,
    participation: pl.DataFrame | None = None,
) -> Callable[[pl.DataFrame], pl.DataFrame]:
    """Validate Lake v2 stock/ETF price limits against dated board/IPO rules."""
    rules_on = _dated_rule_lookup(provider)

    def transform(frame: pl.DataFrame) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        ordered = frame.sort(["instrument_id", "trade_date"])
        derived_cols = (
            ("limit_up", pl.Float64),
            ("limit_down", pl.Float64),
            ("is_suspended", pl.Boolean),
        )
        ordered = ordered.with_columns(
            (pl.col(name) if name in ordered.columns else pl.lit(None))
            .cast(dtype)
            .alias(name)
            for name, dtype in derived_cols
        )
        output_cols = [col for col in ordered.columns if col != "execution_gap"]
        if participation is not None:
            ordered = ordered.join(
                participation.select(
                    "instrument_id",
                    pl.col("trade_date").cast(ordered.schema["trade_date"]),
                    pl.col("execution_available").alias("_execution_available"),
                ),
                on=["instrument_id", "trade_date"],
                how="left",
                validate="1:1",
            )
        else:
            ordered = ordered.with_columns(pl.lit(True).alias("_execution_available"))

        check_cols = [
            col
            for col in (
                "instrument_id",
                "trade_date",
                "_execution_available",
                "pre_close",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "is_st",
                "is_suspended",
                "is_valuation_only",
                "limit_up",
                "limit_down",
                "status_source_snapshot_id",
            )
            if col in ordered.columns
        ]
        values: dict[str, list[float | bool | None]] = {
            name: [] for name, _ in derived_cols
        }
        gaps: list[str | None] = []
        for row in ordered.select(check_cols).iter_rows(named=True):
            iid = InstrumentId(int(row["instrument_id"]))
            raw_day = row["trade_date"]
            day = raw_day.isoformat() if isinstance(raw_day, date) else str(raw_day)
            gap: str | None = None
            if day >= start_date and row.get("_execution_available"):
                rules = rules_on(iid, day)
                if rules is not None:
                    gap = _apply_row_execution_rules(row, rules)
            for name, _ in derived_cols:
                values[name].append(row[name])
            gaps.append(gap)

        result = ordered.select(output_cols).with_columns(
            *(
                pl.Series(name, values[name], dtype=dtype)
                for name, dtype in derived_cols
            ),
            pl.Series("execution_gap", gaps, dtype=pl.String),
        )
        if result["execution_gap"].null_count() == result.height:
            return result.drop("execution_gap")
        return result

    return transform
