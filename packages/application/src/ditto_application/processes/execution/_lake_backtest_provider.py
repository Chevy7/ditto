"""Data Layer v2 QueryClock DataProvider and InstrumentRules helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from math import isfinite
from typing import Literal

import polars as pl
from ditto_data.provider import BarQuery, InstrumentQuery
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType
from ditto_data.state.control_store import InstrumentMasterRow
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    cash_stock_board,
    stock_rule_history,
)
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    TradingRuleSet,
)
from ditto_portfolio.accounting.dividends import Distribution

from ditto_application.exceptions import AppBuilderError, AppProcessError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.published_history import open_trading_schedule
from ditto_application.research_dataset_inputs import parse_lake_version_id

__all__ = [
    "LakeBacktestDataProvider",
    "assert_lake_version_usable",
    "build_lake_instrument_rules",
    "load_lake_cash_dividends",
    "resolve_lake_benchmark",
    "resolve_lake_roster",
]

_EXCHANGE_TO_MIC: dict[str, str] = {
    "SSE": "XSHG",
    "SZSE": "XSHE",
    "BSE": "XBSE",
    "XSHG": "XSHG",
    "XSHE": "XSHE",
    "XBSE": "XBSE",
}


def assert_lake_version_usable(
    lake_market: LakeMarketReader,
    data_version_id: str,
) -> tuple[str, int]:
    """Validate that a Lake v2 generation version id is intact and usable."""
    normalized = data_version_id.removeprefix("canonical:")
    parsed = parse_lake_version_id(normalized)
    if parsed is None:
        raise AppProcessError(
            f"invalid Lake v2 data_version_id: {data_version_id!r}",
            details={"data_version_id": data_version_id},
        )
    dataset_key, pinned_gen = parsed
    wm = lake_market.control_store.get_watermark(dataset_key)
    if wm is None:
        raise AppProcessError(
            f"Lake v2 dataset watermark missing: {dataset_key}",
            details={"dataset_key": dataset_key},
        )
    if wm.status == "failed":
        raise AppProcessError(
            f"Lake v2 dataset watermark is failed: {dataset_key}",
            details={"dataset_key": dataset_key},
        )
    current_gen = max(
        lake_market.control_store.latest_generation_id(dataset_key),
        wm.lake_generation_id,
    )
    if pinned_gen > 0 and current_gen < pinned_gen:
        raise AppProcessError(
            f"Lake v2 dataset {dataset_key} generation {pinned_gen} is unavailable",
            details={
                "dataset_key": dataset_key,
                "pinned_generation": pinned_gen,
                "current_generation": current_gen,
            },
        )
    return dataset_key, pinned_gen


def resolve_lake_roster(
    lake_market: LakeMarketReader,
    *,
    asset_class: Literal["stock", "etf"],
    start: date,
    end: date,
    instrument_ids: Sequence[int] | None = None,
) -> list[InstrumentMasterRow]:
    """Select active/historically listed instruments covering ``[start, end]``."""
    rows = lake_market.control_store.list_instruments(
        asset_class=asset_class,
        instrument_ids=instrument_ids,
    )
    selected = [
        row
        for row in rows
        if (row.list_date is None or row.list_date <= end)
        and (row.delist_date is None or row.delist_date > start)
    ]
    if not selected:
        raise AppBuilderError(
            f"no {asset_class} instruments available in Lake v2 for {start}..{end}"
        )
    return selected


def resolve_lake_benchmark(
    lake_market: LakeMarketReader,
    benchmark_code: str | None,
    explicit_id: InstrumentId | None = None,
) -> tuple[InstrumentId | None, str | None]:
    """Resolve benchmark ticker/id from ``StateControlStore`` when configured."""
    if explicit_id is not None:
        row = lake_market.control_store.get_instrument(int(explicit_id))
        return explicit_id, (row.ts_code if row is not None else benchmark_code)
    if not benchmark_code:
        return None, None
    resolved = lake_market.control_store.resolve_instrument_id(benchmark_code)
    if resolved is not None:
        return InstrumentId(resolved), benchmark_code
    # Fallback lookup when benchmark exists only as an index row.
    index_rows = lake_market.control_store.list_instruments(
        asset_class="index", search=benchmark_code, limit=5
    )
    for row in index_rows:
        if benchmark_code in {row.ts_code, row.ticker}:
            return InstrumentId(row.instrument_id), row.ts_code
    return None, benchmark_code


def _single_etf_rules(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    effective_from: str,
) -> InstrumentRules:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    settlement_cycle = row.settlement_cycle if row.settlement_cycle is not None else 1
    limit_pct = row.limit_pct if row.limit_pct is not None else 0.10
    category = row.etf_category or "broad_equity"
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="etf",
            exchange=mic,
            currency="CNY",
            tick_size=0.001,
            lot_size=100,
            multiplier=1.0,
            board_segment=f"{category}_etf",
            lifecycle_state="normal",
            ipo_date=row.list_date.isoformat() if row.list_date else None,
            delisting_date=row.delist_date.isoformat() if row.delist_date else None,
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=effective_from,
            settlement_cycle=settlement_cycle,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00"),
            max_limit_order_quantity=1_000_000,
            max_market_order_quantity=1_000_000,
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date=effective_from,
            commission_rate=commission_rate,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        ),
    )


def _fallback_stock_rules(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    effective_from: str,
    is_st: bool = False,
) -> InstrumentRules:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    board = cash_stock_board("stock", row.exchange, row.ticker) or (
        row.board.lower() if row.board else "main"
    )
    if board == "beijing":
        limit_pct = 0.30
    elif board in {"star", "chinext"}:
        limit_pct = 0.20
    elif is_st:
        limit_pct = 0.05
    else:
        limit_pct = 0.10
    lot_size = 1 if board in {"star", "beijing"} else 100
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="stock",
            exchange=mic,
            currency="CNY",
            tick_size=0.01,
            lot_size=lot_size,
            multiplier=1.0,
            board_segment=board,
            lifecycle_state="normal",
            ipo_date=row.list_date.isoformat() if row.list_date else None,
            delisting_date=row.delist_date.isoformat() if row.delist_date else None,
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=effective_from,
            settlement_cycle=1,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00"),
            min_order_quantity=200 if board == "star" else 1,
            max_limit_order_quantity=100_000 if board == "star" else 1_000_000,
            max_market_order_quantity=50_000 if board == "star" else 1_000_000,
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
    """Build PIT ``InMemoryRuleProvider`` from Tier 2 instrument master + ST flags."""
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}

    for row in instruments:
        iid = InstrumentId(row.instrument_id)
        effective_from = max(
            "2014-01-01",
            row.list_date.isoformat() if row.list_date is not None else "2014-01-01",
        )
        if asset_class == "etf":
            defn, tr, fee = _single_etf_rules(
                row,
                commission_rate=commission_rate,
                effective_from=min(effective_from, start),
            )
            definitions[iid] = defn
            trading_rules[iid] = [tr]
            fee_schedules[iid] = [fee]
            continue

        st_map = (risk_warning_by_instrument or {}).get(row.instrument_id, {})
        board = cash_stock_board("stock", row.exchange, row.ticker)
        used_history = False
        if (
            board is not None
            and row.list_date is not None
            and trading_days
            and start >= "2014-01-01"
        ):
            listing = CashEquityListing(
                instrument_id=iid,
                ticker=row.ticker,
                asset_class="stock",
                exchange=row.exchange,
                list_date=row.list_date.isoformat(),
                delist_date=row.delist_date.isoformat() if row.delist_date else None,
            )
            try:
                history = stock_rule_history(
                    listing,
                    commission_rate=commission_rate,
                    start=start,
                    end=end,
                    trading_days=trading_days,
                    risk_warning=st_map,
                )
            except ValueError:
                history = ()
            if history:
                definitions[iid] = history[0][0]
                trading_rules[iid] = [item[1] for item in history]
                fee_schedules[iid] = [item[2] for item in history]
                used_history = True

        if not used_history:
            latest_st = (
                st_map.get(max(st_map), False) if st_map else ("ST" in row.name.upper())
            )
            defn, tr, fee = _fallback_stock_rules(
                row,
                commission_rate=commission_rate,
                effective_from=min(effective_from, start),
                is_st=latest_st,
            )
            definitions[iid] = defn
            trading_rules[iid] = [tr]
            fee_schedules[iid] = [fee]

    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def load_lake_cash_dividends(
    lake_market: LakeMarketReader,
    *,
    asset_class: Literal["stock", "etf"],
    clock: QueryClock,
    start: date,
    end: date,
    instrument_ids: Sequence[int],
) -> tuple[Distribution, ...]:
    """Load PIT-visible cash/share distributions from Tier 1 dividend datasets."""
    dataset_key = "etf_dividend" if asset_class == "etf" else "ref_dividend"
    frame = lake_market.query_dataset(
        dataset_key,
        clock=clock,
        instrument_ids=instrument_ids,
    )
    if frame.is_empty():
        return ()
    version_id = lake_market.version_id(dataset_key)
    distributions: list[Distribution] = []
    for row in frame.to_dicts():
        ex_date = row.get("ex_date")
        record_date = row.get("record_date")
        ann_date = row.get("ann_date")
        pay_date = row.get("pay_date")
        if not (
            isinstance(ex_date, date)
            and isinstance(record_date, date)
            and isinstance(ann_date, date)
        ):
            continue
        if not (start <= ex_date <= end):
            continue
        raw_cash = (
            row.get("div_cash") if asset_class == "etf" else row.get("cash_div_tax")
        )
        cash = (
            float(raw_cash)
            if isinstance(raw_cash, (int, float)) and isfinite(float(raw_cash))
            else 0.0
        )
        raw_stk = 0.0 if asset_class == "etf" else row.get("stk_div")
        share_ratio = (
            float(raw_stk)
            if isinstance(raw_stk, (int, float)) and isfinite(float(raw_stk))
            else 0.0
        )
        if cash <= 0.0 and share_ratio <= 0.0:
            continue
        effective_pay = (
            pay_date if isinstance(pay_date, date) and pay_date >= ex_date else ex_date
        )
        try:
            distributions.append(
                Distribution(
                    instrument_id=InstrumentId(int(row["instrument_id"])),
                    record_date=record_date,
                    ex_date=ex_date,
                    pay_date=effective_pay,
                    gross_per_share=max(0.0, cash),
                    announcement_date=ann_date,
                    source_snapshot_id=version_id,
                    source_ticker=str(row.get("ts_code") or ""),
                    share_ratio=max(0.0, share_ratio),
                    listing_date=ex_date if share_ratio > 0 else None,
                    asset_class=asset_class,
                )
            )
        except ValueError:
            continue
    return tuple(distributions)


def _enrich_bar_frame(
    frame: pl.DataFrame,
    *,
    asset_class: Literal["stock", "etf"],
    version_id: str,
) -> pl.DataFrame:
    extras: list[pl.Expr] = [
        pl.lit(version_id).alias("source_snapshot_id"),
        pl.lit(version_id).alias("adjustment_source_snapshot_id"),
        pl.lit(False).alias("is_valuation_only"),
    ]
    if "knowledge_date" not in frame.columns:
        extras.append(pl.col("trade_date").alias("knowledge_date"))
    if "valuation_date" not in frame.columns:
        extras.append(pl.col("trade_date").alias("valuation_date"))
    if "up_limit" in frame.columns and "limit_up" not in frame.columns:
        extras.append(pl.col("up_limit").alias("limit_up"))
    if "down_limit" in frame.columns and "limit_down" not in frame.columns:
        extras.append(pl.col("down_limit").alias("limit_down"))
    if asset_class == "etf":
        if "is_suspended" not in frame.columns:
            extras.append(
                (pl.col("volume").fill_null(0.0) <= 0.0).alias("is_suspended")
            )
        if "limit_pct" in frame.columns:
            limit = pl.col("limit_pct").fill_null(0.10)
            if "limit_up" not in frame.columns:
                extras.append(
                    (pl.col("pre_close") * (1.0 + limit)).round(3).alias("limit_up")
                )
            if "limit_down" not in frame.columns:
                extras.append(
                    (pl.col("pre_close") * (1.0 - limit)).round(3).alias("limit_down")
                )
    return frame.with_columns(extras).sort(["instrument_id", "trade_date"])


class LakeBacktestDataProvider:
    """DataProvider implementation backed by Data Layer v2 ``LakeMarketReader``."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        asset_class: Literal["stock", "etf"],
        clock: QueryClock,
        id_map: Mapping[str, InstrumentId],
        benchmark_ticker: str | None = None,
        benchmark_id: InstrumentId | None = None,
    ) -> None:
        self._lake_market = lake_market
        self._asset_class: Literal["stock", "etf"] = asset_class
        self._clock = clock
        self._id_map = dict(id_map)
        self._benchmark_ticker = benchmark_ticker
        self._benchmark_id = benchmark_id
        self._dataset_key = "etf_daily" if asset_class == "etf" else "equity_daily"

    @property
    def version_id(self) -> str:
        """Return Lake v2 version identifier for the primary bar dataset."""
        return self._lake_market.version_id(self._dataset_key)

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Read PIT-truncated stock, ETF, or benchmark index bars from Tier 1 lake."""
        start = date.fromisoformat(query.start)
        end = date.fromisoformat(query.end)
        effective_clock = (
            min(QueryClock.post_close(date.fromisoformat(query.asof)), self._clock)
            if query.asof is not None
            else self._clock
        )

        if query.dataset_id == "index_daily":
            return self._get_index_bars(
                query, start=start, end=end, clock=effective_clock
            )

        instrument_ids = [
            int(iid)
            for ticker in query.instruments
            if (iid := self._id_map.get(ticker)) is not None
        ]
        if not instrument_ids:
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "knowledge_date": pl.Date,
                    "valuation_date": pl.Date,
                    "open": pl.Float64,
                    "high": pl.Float64,
                    "low": pl.Float64,
                    "close": pl.Float64,
                    "pre_close": pl.Float64,
                    "volume": pl.Float64,
                    "amount": pl.Float64,
                    "is_suspended": pl.Boolean,
                    "limit_up": pl.Float64,
                    "limit_down": pl.Float64,
                    "source_snapshot_id": pl.String,
                    "adjustment_source_snapshot_id": pl.String,
                }
            )

        adj = AdjType(query.adj) if query.adj else AdjType.NONE
        frame = self._load_asset_bars(
            start=start,
            end=end,
            clock=effective_clock,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        if frame.is_empty():
            return frame
        return _enrich_bar_frame(
            frame, asset_class=self._asset_class, version_id=self.version_id
        )

    def _load_asset_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: AdjType,
    ) -> pl.DataFrame:
        if self._asset_class != "etf":
            return self._lake_market.bars(
                asset_class="stock",
                clock=clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        frame = self._lake_market.query_dataset(
            "etf_daily",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids,
        )
        if not frame.is_empty() and adj != AdjType.NONE:
            if "fund_adj" in frame.columns and "adj_factor" not in frame.columns:
                frame = frame.with_columns(pl.col("fund_adj").alias("adj_factor"))
            frame = apply_lake_adjustment(frame, adj=adj, asof=clock.as_of_date)
        return frame

    def _get_index_bars(
        self,
        query: BarQuery,
        *,
        start: date,
        end: date,
        clock: QueryClock,
    ) -> pl.DataFrame:
        frame = self._lake_market.query_dataset(
            "index_daily",
            clock=clock,
            start=start,
            end=end,
        )
        if frame.is_empty():
            return frame
        codes = list(query.instruments)
        filtered = frame.filter(pl.col("index_code").is_in(codes))
        if filtered.is_empty():
            return filtered
        bench_id = int(self._benchmark_id) if self._benchmark_id is not None else 0
        version_id = self._lake_market.version_id("index_daily")
        return filtered.with_columns(
            pl.lit(bench_id, dtype=pl.Int64).alias("instrument_id"),
            pl.col("trade_date").alias("knowledge_date"),
            pl.col("trade_date").alias("valuation_date"),
            pl.lit(False).alias("is_suspended"),
            pl.lit(None, dtype=pl.Float64).alias("limit_up"),
            pl.lit(None, dtype=pl.Float64).alias("limit_down"),
            pl.lit(version_id).alias("source_snapshot_id"),
        ).sort(["instrument_id", "trade_date"])

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return open trading days in ``[start, end]`` from Tier 2 control store."""
        calendar = self._lake_market.calendar(start, end)
        return open_trading_schedule(calendar, start, end)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """Return matching instruments from Tier 2 ``instrument_master``."""
        rows = self._lake_market.control_store.list_instruments(
            asset_class=query.asset_class,
            exchange=query.exchange,
        )
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame(
            [
                {
                    "instrument_id": row.instrument_id,
                    "ts_code": row.ts_code,
                    "ticker": row.ticker,
                    "name": row.name,
                    "asset_class": row.asset_class,
                    "exchange": row.exchange,
                    "list_date": row.list_date.isoformat() if row.list_date else None,
                    "delist_date": row.delist_date.isoformat()
                    if row.delist_date
                    else None,
                }
                for row in rows
            ]
        )

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """Return empty factor frame (factors compile over bars/fundamentals)."""
        _ = (name, instruments, start, end, asof)
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "value": pl.Float64,
            }
        )

    def fundamental_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """Return PIT financial TTM snapshot from ``equity_financial_ttm``."""
        empty_schema = {
            "instrument_id": pl.Int64,
            "roe": pl.Float64,
            "net_margin": pl.Float64,
            "eps": pl.Float64,
        }
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(QueryClock.post_close(as_of_date), self._clock)
        frame = self._lake_market.query_dataset(
            "equity_financial_ttm",
            clock=clock,
            instrument_ids=ids,
        )
        if frame.is_empty():
            return pl.DataFrame(schema=empty_schema)
        latest = (
            frame.sort(["instrument_id", "available_date", "end_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
        )
        return latest.with_columns(
            pl.coalesce(["roe_ttm", "roe_q"]).alias("roe"),
            pl.col("net_margin").cast(pl.Float64),
            pl.coalesce(["eps_ttm", "eps_q"]).alias("eps"),
        ).sort("instrument_id")

    def classification_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """Return PIT industry classification snapshot from ``ref_industry_member``."""
        empty_schema = {"instrument_id": pl.Int64, "sector_id": pl.String}
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(QueryClock.post_close(as_of_date), self._clock)
        frame = self._lake_market.query_dataset(
            "ref_industry_member",
            clock=clock,
            instrument_ids=ids,
        )
        if frame.is_empty():
            return pl.DataFrame(schema=empty_schema)
        return (
            frame.sort(["instrument_id", "effective_from"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
            .select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("industry_code").cast(pl.String).alias("sector_id"),
            )
            .sort("instrument_id")
        )
