"""Assemble observed ordinary research rules and market inputs (#723)."""

from collections.abc import Callable
from dataclasses import dataclass

import polars as pl
from ditto_data.services.market_status import effective_list_bound
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    cash_stock_board,
    ordinary_equity_rules,
    ordinary_execution_fields,
    stock_rule_history,
)
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import InstrumentRules
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import Distribution

from ditto_application.exceptions import AppBuilderError


@dataclass(frozen=True)
class HistoricalRuleInputs:
    """The frozen listing, calendar and status evidence of one ordinary request."""

    roster: list[dict[str, object]]
    trading_days: list[str]
    stock_status: pl.DataFrame | None
    etf_reference: pl.DataFrame | None = None


def build_ordinary_rules(
    metadata: MetadataService | None,
    instrument_ids: list[int],
    *,
    asset_class: str,
    commission_rate: float,
    period: tuple[str, str],
    historical_inputs: HistoricalRuleInputs | None = None,
) -> InMemoryRuleProvider:
    """Bind every frozen member to an explicitly covered listing."""
    start, end = period
    historical_roster = historical_inputs.roster if historical_inputs else None
    stock_status = historical_inputs.stock_status if historical_inputs else None
    trading_days = historical_inputs.trading_days if historical_inputs else []
    rules: dict[InstrumentId, tuple[InstrumentRules, ...]] = {}
    frozen = (
        {int(str(row["instrument_id"])): row for row in historical_roster}
        if historical_roster is not None
        else None
    )
    if frozen is None and metadata is None:
        raise AppBuilderError("instrument definitions are required")
    status_by_id = (
        stock_status.select(
            "instrument_id", pl.col("trade_date").cast(pl.String), "is_st"
        )
        .filter(pl.col("trade_date").is_between(pl.lit(start), pl.lit(end)))
        .partition_by("instrument_id", as_dict=True)
        if stock_status is not None
        else {}
    )
    reference_by_id = (
        historical_inputs.etf_reference.partition_by("instrument_id", as_dict=True)
        if historical_inputs is not None and historical_inputs.etf_reference is not None
        else {}
    )
    for iid in instrument_ids:
        record = (
            frozen.get(iid)
            if frozen is not None
            else metadata.instrument.get_instrument(iid)
            if metadata is not None
            else None
        )
        if record is None or record.get("asset_class") != asset_class:
            raise AppBuilderError(f"missing or mismatched asset definition: {iid}")
        listing = CashEquityListing(
            instrument_id=InstrumentId(iid),
            ticker=str(record["ticker"]),
            asset_class=asset_class,
            exchange=str(record["exchange"]),
            list_date=str(record["list_date"]),
            delist_date=str(record["delist_date"])
            if record.get("delist_date")
            else None,
        )
        if historical_inputs is not None and asset_class == "etf":
            if listing.list_date > end:
                continue
            if historical_inputs.etf_reference is None:
                raise AppBuilderError(f"missing frozen etf_reference: {iid} {start}")
            rules[InstrumentId(iid)] = etf_rule_history(
                listing,
                facts=reference_by_id.get((iid,), pl.DataFrame()).to_dicts(),
                commission_rate=commission_rate,
                start=max(start, listing.list_date),
                end=end,
                trading_days=trading_days,
            )
            continue
        if historical_roster is not None and cash_stock_board(
            listing.asset_class, listing.exchange, listing.ticker
        ):
            first = effective_list_bound(listing.list_date, listing.exchange)
            if first > end:
                continue
            rules[InstrumentId(iid)] = stock_rule_history(
                listing,
                commission_rate=commission_rate,
                start=max(start, first),
                end=end,
                trading_days=trading_days or [],
                risk_warning=dict(
                    status_by_id[(iid,)]
                    .select(pl.col("trade_date").cast(pl.String), "is_st")
                    .iter_rows()
                )
                if (iid,) in status_by_id
                else None,
            )
            continue
        rules[InstrumentId(iid)] = (
            ordinary_equity_rules(
                listing,
                commission_rate=commission_rate,
                start=start,
                end=end,
                historical_reconstruction=historical_roster is not None,
            ),
        )
    return InMemoryRuleProvider(
        definitions={iid: history[0][0] for iid, history in rules.items()},
        trading_rules={
            iid: [rule[1] for rule in history] for iid, history in rules.items()
        },
        fee_schedules={
            iid: [rule[2] for rule in history] for iid, history in rules.items()
        },
    )


def ordinary_rule_description(
    provider: InMemoryRuleProvider, instrument_id: int, day: str
) -> str | None:
    """Saved report wording comes from the exact rule used by execution."""
    rule = provider.get_rules(day, [InstrumentId(instrument_id)]).get(
        InstrumentId(instrument_id)
    )
    if rule is None:
        return None
    definition, trading, _ = rule
    if definition.ipo_date is not None and day < definition.ipo_date:
        return None
    band = (
        "无日涨跌幅限制"
        if trading.price_limit_pct is None
        else f"涨跌幅 {trading.price_limit_pct:.0%}"
    )
    registration = (
        "2020-08-24" if definition.board_segment == "chinext" else "2023-04-10"
    )
    if (
        trading.price_limit_pct is None
        and definition.board_segment not in {"star", "beijing"}
        and (definition.ipo_date or "") < registration
    ):
        band = "上市首日申报价格范围"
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
    category = {
        "equity_etf": "股票 ETF",
        "bond_etf": "债券 ETF",
        "gold_etf": "黄金 ETF",
        "cross_border_etf": "跨境 ETF",
        "money_etf": "货币 ETF",
        "commodity_futures_etf": "商品期货 ETF",
    }.get(definition.board_segment, definition.board_segment)
    return (
        f"{definition.exchange}/{category}/{trading.as_of_date}"
        + f" · {band} · {quantity}"
        + f" · 报价 {definition.tick_size:g} 元 · T+{trading.settlement_cycle}"
        + (
            " · 规则依据 docs/evidence/star-rules-755.md"
            if definition.board_segment == "star"
            else " · ETF 历史品类与规则声明已冻结"
            if definition.asset_class == "etf"
            else ""
        )
    )


def attach_ordinary_rule_descriptions(
    provider: InMemoryRuleProvider, participation: pl.DataFrame
) -> pl.DataFrame:
    """Resolve wording at rule changes, then join to the dated participation grid."""
    changes = (
        pl.DataFrame(
            [
                (int(iid), day, ordinary_rule_description(provider, int(iid), day))
                for iid in participation["instrument_id"].unique()
                for day in provider.change_dates(InstrumentId(iid))
            ],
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
    return (
        participation.with_columns(
            pl.col("trade_date").cast(pl.Date).alias("_rule_day")
        )
        .sort("_rule_day", maintain_order=True)
        .join_asof(changes, on="_rule_day", by="instrument_id", check_sortedness=False)
        .drop("_rule_day")
    )


def ordinary_market_transform(
    provider: InMemoryRuleProvider,
    *,
    start_date: str,
    participation: pl.DataFrame | None = None,
    cash_dividends: tuple[Distribution, ...] = (),
    share_conversions: tuple[ShareConversion, ...] = (),
) -> Callable[[pl.DataFrame], pl.DataFrame]:
    """Use real status/limits for stocks and the verified ETF limit formula."""
    dividends = {
        (int(e.instrument_id), e.ex_date.isoformat()): e for e in cash_dividends
    }
    conversions = {
        (int(e.instrument_id), e.effective_date.isoformat()): e
        for e in share_conversions
    }

    def transform(frame: pl.DataFrame) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        # Following-session action checks require the observed native reference.
        previous_factor = (
            pl.coalesce("valuation_prior_native_factor", "adj_factor")
            if "valuation_prior_native_factor" in frame.columns
            else pl.col("adj_factor")
        )
        ordered = frame.sort(["instrument_id", "trade_date"]).with_columns(
            previous_factor.shift(1).over("instrument_id").alias("_previous_adj"),
            pl.col("close").shift(1).over("instrument_id").alias("_previous_close"),
        )
        # Every batch has the same execution schema, including long warmup blocks
        # whose first 100 rows have no derived values yet.
        derived = {
            "limit_up": pl.Float64,
            "limit_down": pl.Float64,
            "is_suspended": pl.Boolean,
        }
        ordered = ordered.with_columns(
            (pl.col(name) if name in ordered.columns else pl.lit(None))
            .cast(dtype)
            .alias(name)
            for name, dtype in derived.items()
        )
        output_schema = {
            name: dtype
            for name, dtype in ordered.schema.items()
            if name not in {"_previous_adj", "_previous_close"}
        }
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
        parts: list[pl.DataFrame] = []
        # ponytail: bounded scalar domain validation; vectorize only if publication
        # profiles justify replacing the shared corporate-action and tick rules.
        for batch in ordered.iter_slices(n_rows=50_000):
            rows = batch.to_dicts()
            for row in rows:
                iid = InstrumentId(int(row["instrument_id"]))
                day = str(row["trade_date"])
                available = row.pop("_execution_available")
                if day >= start_date and available:
                    conversion = conversions.get((int(iid), day))
                    dividend = dividends.get((int(iid), day))
                    rules = provider.get_rules(day, [iid]).get(iid)
                    if rules is None:
                        raise AppBuilderError(f"missing execution rules: {iid} {day}")
                    try:
                        row.update(
                            ordinary_execution_fields(
                                row,
                                rules,
                                start_date=start_date,
                                share_ratio=dividend.share_ratio if dividend else 0.0,
                                cash_dividend=dividend.gross_per_share
                                if dividend
                                else None,
                                conversion_ratio=conversion.ratio
                                if conversion
                                else 0.0,
                                factor_drift_quanta=conversion.factor_drift_quanta
                                if conversion
                                else 0,
                            )
                        )
                    except ValueError as exc:
                        raise AppBuilderError(str(exc)) from exc
                row.pop("_previous_adj")
                row.pop("_previous_close")
                if row.get("source") != "tushare":
                    raise AppBuilderError(
                        f"unknown execution volume/amount units: {iid} {day}"
                    )
                # Tushare daily/fund_daily: volume is lots, amount is CNY thousands.
                row["volume"] *= 100
                row["amount"] *= 1000
            parts.append(pl.DataFrame(rows, schema=output_schema))
        return pl.concat(parts, how="diagonal_relaxed")

    return transform
