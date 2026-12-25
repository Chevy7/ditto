"""Data Layer v2 QueryClock BacktestMarketPort adapter for Track 2 backtests."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Literal

import polars as pl
from ditto_backtest.market_port import BarQuery, InstrumentQuery
from ditto_kernel.identity import InstrumentId
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    VintageAlignSpec,
)
from ditto_kernel.microstructure import DEFAULT_ETF_LIMIT_PCT
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_application.processes.backtest_lake.lake_rules_and_actions import (
    _ONE_WORD_TOL,
    LakeBacktestMarketPort,
    _AdjEnumLike,
    _AdjMode,
    _normalize_adj,
)

__all__ = [
    "LakeBacktestDataProvider",
    "financial_knowledge_clock",
]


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
        # The exchange rule Wave 2 and published Paper inputs derive limits with,
        # preferring persisted physical etf_limit columns when populated.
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

    # Vectorized microstructure fields consumed by Track 2 SquareRootImpactSlippage
    # and AShareFillModel (vwap, adv_20d, volatility_20d, is_one_word_limit).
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
        # Use split-adjusted close when raw bars carry adj_factor/fund_adj so
        # corporate splits do not spike 20d volatility; lag by 1 session for PIT.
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


def financial_knowledge_clock(
    reference_store: ReferenceReaderPort,
    as_of_date: date,
) -> QueryClock:
    """
    Resolve PIT QueryClock for disclosures known on or before ``as_of_date``.

    Under local-213 T1.8, all financial/event announcements made on day ``A``
    (trading day or weekend/holiday) become visible at
    ``PRE_OPEN(next_trading_day(A))``. Callers must pair this with an explicit
    ``coalesce(f_ann_date, ann_date) <= as_of_date`` bound so later disclosures
    within the same non-trading block never leak.
    """
    try:
        next_open = reference_store.next_trading_day(as_of_date)
    except LookupError:
        return QueryClock.post_close(as_of_date)
    return QueryClock.pre_open(next_open)


def _filter_effective_ann_cutoff(frame: pl.DataFrame, as_of_date: date) -> pl.DataFrame:
    ann_cols = [col for col in ("first_ann_date", "ann_date") if col in frame.columns]
    if not ann_cols or frame.is_empty():
        return frame
    anchor = pl.coalesce(ann_cols) if len(ann_cols) > 1 else pl.col(ann_cols[0])
    return frame.filter(anchor.is_not_null() & (anchor <= as_of_date))


class LakeBacktestDataProvider:
    """BacktestMarketPort adapter backed by Data Layer v2 ``LakeMarketReader``."""

    def __init__(
        self,
        *,
        lake_market: LakeBacktestMarketPort,
        asset_class: Literal["stock", "etf"],
        clock: QueryClock,
        id_map: Mapping[str, InstrumentId],
        benchmark_ticker: str | None = None,
        benchmark_id: InstrumentId | None = None,
        default_adj: str | _AdjEnumLike = "none",
    ) -> None:
        self._lake_market = lake_market
        self._asset_class: Literal["stock", "etf"] = asset_class
        self._clock = clock
        self._id_map = dict(id_map)
        self._benchmark_ticker = benchmark_ticker
        self._benchmark_id = benchmark_id
        self._default_adj = default_adj
        self._etf_instrument_ids: frozenset[int] = frozenset()
        self._stock_status: pl.DataFrame | None = None
        self._roster_bounds: dict[int, tuple[date | None, date | None]] = {}
        self._dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"

    def bind_etf_instruments(self, etf_instrument_ids: Collection[int]) -> None:
        """Register ETF instrument ids queried alongside stocks in mixed rosters."""
        self._etf_instrument_ids = frozenset(int(i) for i in etf_instrument_ids)

    def bind_stock_status(
        self,
        stock_status: pl.DataFrame | None,
        *,
        roster_bounds: Mapping[int, tuple[date | None, date | None]] | None = None,
    ) -> None:
        """Attach PIT stock status metadata and listing bounds for carry marks."""
        self._stock_status = stock_status
        self._roster_bounds = dict(roster_bounds) if roster_bounds is not None else {}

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

        if query.dataset_id in {"index_daily", "idx_bar_daily", "idx_bars_daily"}:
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

        requested_adj = _normalize_adj(query.adj) if query.adj else "none"
        default_adj = _normalize_adj(self._default_adj)
        adj: _AdjMode = default_adj if requested_adj == "none" else requested_adj
        if self._asset_class == "stock" and self._etf_instrument_ids:
            return self._get_mixed_stock_etf_bars(
                query=query,
                start=start,
                end=end,
                clock=effective_clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )

        frame = self._load_asset_bars(
            start=start,
            end=end,
            clock=effective_clock,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        enriched = (
            _enrich_bar_frame(
                frame,
                asset_class=self._asset_class,
                version_id=self.version_id,
                already_adjusted=(adj != "none"),
            )
            if not frame.is_empty()
            else frame
        )
        has_unpriced_susp = (
            self._asset_class == "stock"
            and query.with_execution_state
            and not enriched.is_empty()
            and "is_suspended" in enriched.columns
            and "close" in enriched.columns
            and enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            ).height
            > 0
        )
        if (
            self._asset_class == "stock"
            and query.with_execution_state
            and (
                (self._stock_status is not None and not self._stock_status.is_empty())
                or has_unpriced_susp
            )
        ):
            enriched = self._attach_stock_status_and_carry_marks(
                enriched,
                start=start,
                end=end,
                clock=effective_clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        return enriched

    def _attach_stock_status_and_carry_marks(
        self,
        enriched: pl.DataFrame,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        cutoff = min(end, clock.as_of_date)
        status_parts: list[pl.DataFrame] = []
        if self._stock_status is not None and not self._stock_status.is_empty():
            filtered_status = self._stock_status.filter(
                pl.col("instrument_id").is_in(instrument_ids)
                & pl.col("trade_date").is_between(start, cutoff)
            )
            if not filtered_status.is_empty():
                status_parts.append(
                    filtered_status.select(
                        "instrument_id", "trade_date", "is_suspended", "is_st"
                    )
                )
        if (
            not enriched.is_empty()
            and "is_suspended" in enriched.columns
            and "close" in enriched.columns
        ):
            unpriced = enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            )
            if not unpriced.is_empty():
                status_parts.append(
                    unpriced.select(
                        pl.col("instrument_id").cast(pl.Int64),
                        pl.col("trade_date").cast(pl.Date),
                        pl.lit(True, dtype=pl.Boolean).alias("is_suspended"),
                        (
                            pl.col("is_st").cast(pl.Boolean).fill_null(False)
                            if "is_st" in unpriced.columns
                            else pl.lit(False, dtype=pl.Boolean)
                        ).alias("is_st"),
                    )
                )
                enriched = enriched.filter(
                    ~(
                        pl.col("is_suspended").fill_null(False)
                        & pl.col("close").is_null()
                    )
                )
        if not status_parts:
            return enriched
        status = (
            status_parts[0]
            if len(status_parts) == 1
            else pl.concat(status_parts, how="vertical").unique(
                subset=["instrument_id", "trade_date"], keep="first"
            )
        )
        if not enriched.is_empty():
            status_overlay = status.select(
                "instrument_id",
                "trade_date",
                pl.col("is_suspended").alias("_st_suspended"),
                pl.col("is_st").alias("_st_flag"),
            )
            enriched = (
                enriched.join(
                    status_overlay, on=["instrument_id", "trade_date"], how="left"
                )
                .with_columns(
                    pl.coalesce("_st_suspended", "is_suspended").alias("is_suspended"),
                    pl.coalesce("_st_flag", "is_st").alias("is_st"),
                )
                .drop("_st_suspended", "_st_flag")
            )
        carry = self._build_suspension_carry_bars(
            enriched, status=status, cutoff=cutoff, clock=clock, adj=adj
        )
        if carry is None:
            return enriched
        if enriched.is_empty():
            return carry.sort(["instrument_id", "trade_date"])
        return pl.concat([enriched, carry], how="diagonal_relaxed").sort(
            ["instrument_id", "trade_date"]
        )

    def _build_suspension_carry_bars(
        self,
        enriched: pl.DataFrame,
        *,
        status: pl.DataFrame,
        cutoff: date,
        clock: QueryClock,
        adj: _AdjMode,
    ) -> pl.DataFrame | None:
        suspended = status.filter(pl.col("is_suspended"))
        if suspended.is_empty():
            return None
        if not enriched.is_empty():
            suspended = suspended.join(
                enriched.select("instrument_id", "trade_date"),
                on=["instrument_id", "trade_date"],
                how="anti",
            )
        if self._roster_bounds and not suspended.is_empty():
            keep_mask = [
                self._within_listing_bounds(
                    int(row["instrument_id"]), row["trade_date"]
                )
                for row in suspended.select("instrument_id", "trade_date").iter_rows(
                    named=True
                )
            ]
            suspended = suspended.filter(pl.Series("_keep", keep_mask))
        if suspended.is_empty():
            return None

        susp_ids = sorted(
            {int(x) for x in suspended.get_column("instrument_id").to_list()}
        )
        history = self._load_asset_bars(
            start=date(1990, 1, 1),
            end=cutoff,
            clock=clock,
            instrument_ids=susp_ids,
            adj=adj,
        )
        if history.is_empty():
            return None
        if "close" in history.columns:
            history = history.filter(
                pl.col("close").is_not_null() & (pl.col("close") > 0.0)
            )
            if history.is_empty():
                return None
        prior_cols = [
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date).alias("_anchor_date"),
            pl.col("close").cast(pl.Float64).alias("_anchor_close"),
            pl.col("adj_factor").cast(pl.Float64).alias("_anchor_adj")
            if "adj_factor" in history.columns
            else pl.lit(1.0, dtype=pl.Float64).alias("_anchor_adj"),
            pl.col("ticker").cast(pl.String).alias("_anchor_ticker")
            if "ticker" in history.columns
            else (
                pl.col("ts_code").cast(pl.String).alias("_anchor_ticker")
                if "ts_code" in history.columns
                else pl.lit("", dtype=pl.String).alias("_anchor_ticker")
            ),
            pl.col("board").cast(pl.String).alias("_anchor_board")
            if "board" in history.columns
            else pl.lit("main", dtype=pl.String).alias("_anchor_board"),
        ]
        prior = (
            history.select(prior_cols)
            .sort(["_anchor_date", "instrument_id"])
            .unique(
                subset=["instrument_id", "_anchor_date"],
                keep="last",
                maintain_order=True,
            )
            .sort(["_anchor_date", "instrument_id"])
        )
        matched = (
            suspended.select("instrument_id", "trade_date", "is_st")
            .sort(["trade_date", "instrument_id"])
            .join_asof(
                prior,
                left_on="trade_date",
                right_on="_anchor_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
                check_sortedness=False,
            )
            .filter(pl.col("_anchor_close").is_not_null())
        )
        if matched.is_empty():
            return None
        return matched.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("_anchor_ticker").alias("ticker"),
            pl.col("_anchor_board").alias("board"),
            pl.col("_anchor_close").alias("open"),
            pl.col("_anchor_close").alias("high"),
            pl.col("_anchor_close").alias("low"),
            pl.col("_anchor_close").alias("close"),
            pl.col("_anchor_close").alias("pre_close"),
            pl.lit(0.0, dtype=pl.Float64).alias("volume"),
            pl.lit(0.0, dtype=pl.Float64).alias("amount"),
            pl.col("_anchor_adj").alias("adj_factor"),
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
            pl.lit(None, dtype=pl.Float64).alias("limit_up"),
            pl.lit(None, dtype=pl.Float64).alias("limit_down"),
            pl.lit(True, dtype=pl.Boolean).alias("is_suspended"),
            pl.col("is_st").cast(pl.Boolean).fill_null(False).alias("is_st"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
            pl.lit(False, dtype=pl.Boolean).alias("is_one_word_limit"),
            pl.lit(True, dtype=pl.Boolean).alias("is_valuation_only"),
            pl.col("trade_date").cast(pl.Date).alias("knowledge_date"),
            pl.col("_anchor_date").cast(pl.Date).alias("valuation_date"),
            pl.lit(self.version_id, dtype=pl.String).alias("source_snapshot_id"),
            pl.lit(self.version_id, dtype=pl.String).alias(
                "adjustment_source_snapshot_id"
            ),
        )

    def _within_listing_bounds(self, instrument_id: int, trade_date: date) -> bool:
        bounds = self._roster_bounds.get(instrument_id)
        if bounds is None:
            return True
        list_date, delist_date = bounds
        if list_date is not None and trade_date < list_date:
            return False
        return not (delist_date is not None and trade_date >= delist_date)

    def _attach_stock_reference_and_status(
        self,
        frame: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: list[int],
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        out = frame
        if "ticker" not in out.columns or "board" not in out.columns:
            summaries = self._lake_market.reference_store.get_instrument_summaries(
                instrument_ids
            )
            if summaries:
                ref_df = pl.DataFrame(
                    [
                        {
                            "instrument_id": iid,
                            "_ref_ticker": s.vendor_code,
                            "_ref_board": s.board or "main",
                        }
                        for iid, s in summaries.items()
                    ],
                    schema={
                        "instrument_id": pl.Int64,
                        "_ref_ticker": pl.String,
                        "_ref_board": pl.String,
                    },
                )
                out = out.join(ref_df, on="instrument_id", how="left")
                exprs: list[pl.Expr] = []
                if "ticker" not in frame.columns:
                    exprs.append(pl.col("_ref_ticker").fill_null("").alias("ticker"))
                if "board" not in frame.columns:
                    exprs.append(pl.col("_ref_board").fill_null("main").alias("board"))
                out = out.with_columns(exprs).drop(["_ref_ticker", "_ref_board"])
        if "is_st" not in out.columns:
            spine = EvaluationSpine(
                frame=out.select("instrument_id", "trade_date"),
                decision_phase=ClockPhase.POST_CLOSE,
            )
            st_aligned = self._lake_market.query_aligned(
                "ref_security_status_intervals",
                spine=spine,
                clock=clock,
                columns=("is_st",),
            )
            if "is_st" in st_aligned.columns:
                out = out.with_columns(
                    st_aligned.get_column("is_st")
                    .cast(pl.Boolean, strict=False)
                    .fill_null(False)
                    .alias("is_st")
                )
            else:
                out = out.with_columns(pl.lit(False, dtype=pl.Boolean).alias("is_st"))
        return out

    def _attach_etf_reference(
        self,
        frame: pl.DataFrame,
        *,
        instrument_ids: list[int],
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        need_ticker = "ticker" not in frame.columns
        need_limit = "price_limit_rate" not in frame.columns
        if not need_ticker and not need_limit:
            return frame
        summaries = self._lake_market.reference_store.get_instrument_summaries(
            instrument_ids
        )
        profiles = self._lake_market.reference_store.list_etf_profiles()
        rows: list[dict[str, object]] = []
        for iid in dict.fromkeys(instrument_ids):
            summary = summaries.get(iid)
            prof = profiles.get(iid)
            rows.append(
                {
                    "instrument_id": iid,
                    "_ref_ticker": summary.vendor_code if summary is not None else "",
                    "_ref_limit_rate": float(prof.price_limit_rate)
                    if prof is not None
                    else DEFAULT_ETF_LIMIT_PCT,
                }
            )
        if not rows:
            return frame
        ref_df = pl.DataFrame(
            rows,
            schema={
                "instrument_id": pl.Int64,
                "_ref_ticker": pl.String,
                "_ref_limit_rate": pl.Float64,
            },
        )
        out = frame.join(ref_df, on="instrument_id", how="left")
        exprs: list[pl.Expr] = []
        if need_ticker:
            exprs.append(pl.col("_ref_ticker").fill_null("").alias("ticker"))
        if need_limit:
            exprs.append(
                pl.col("_ref_limit_rate")
                .fill_null(DEFAULT_ETF_LIMIT_PCT)
                .alias("price_limit_rate")
            )
        return out.with_columns(exprs).drop(["_ref_ticker", "_ref_limit_rate"])

    def _load_stock_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        frame = self._lake_market.bars(
            asset_class="stock",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        frame = self._attach_stock_reference_and_status(
            frame, clock=clock, instrument_ids=instrument_ids
        )
        return _scale_hfq_limits(frame, adj=adj)

    def _load_etf_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        frame = self._lake_market.bars(
            asset_class="etf",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        frame = self._attach_etf_reference(frame, instrument_ids=instrument_ids)
        return _scale_hfq_limits(frame, adj=adj)

    def _load_asset_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        if self._asset_class != "etf":
            return self._load_stock_bars(
                start=start,
                end=end,
                clock=clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        return self._load_etf_bars(
            start=start,
            end=end,
            clock=clock,
            instrument_ids=instrument_ids,
            adj=adj,
        )

    def _get_index_bars(
        self,
        query: BarQuery,
        *,
        start: date,
        end: date,
        clock: QueryClock,
    ) -> pl.DataFrame:
        effective_end = min(end, clock.as_of_date)
        if start > effective_end or not query.instruments:
            return pl.DataFrame()
        open_days = [
            d
            for d in self._lake_market.open_trading_dates(start, effective_end)
            if QueryClock.post_close(d) <= clock
        ]
        if not open_days:
            return pl.DataFrame()
        date_spine = EvaluationSpine(
            frame=pl.DataFrame(
                {"trade_date": open_days}, schema={"trade_date": pl.Date}
            ),
            decision_phase=ClockPhase.POST_CLOSE,
        )
        parts: list[pl.DataFrame] = []
        for code in dict.fromkeys(query.instruments):
            idx_iid = self._lake_market.reference_store.resolve_instrument_id(code)
            if (
                idx_iid is None
                and self._benchmark_id is not None
                and self._benchmark_ticker is not None
                and code.upper() == self._benchmark_ticker.upper()
            ):
                idx_iid = int(self._benchmark_id)
            if idx_iid is None:
                continue
            aligned = self._lake_market.query_aligned(
                "idx_bar_daily",
                spine=date_spine,
                clock=clock,
                partition_filter={"instrument_id": str(idx_iid)},
            )
            if "close" in aligned.columns:
                part = aligned.filter(pl.col("close").is_not_null())
                if not part.is_empty():
                    parts.append(part)
        if not parts:
            return pl.DataFrame()
        filtered = pl.concat(parts, how="vertical") if len(parts) > 1 else parts[0]
        bench_id = int(self._benchmark_id) if self._benchmark_id is not None else 0
        version_id = self._lake_market.version_id("idx_bar_daily")
        return filtered.with_columns(
            pl.lit(bench_id, dtype=pl.Int64).alias("instrument_id"),
            pl.col("trade_date").alias("knowledge_date"),
            pl.col("trade_date").alias("valuation_date"),
            pl.lit(False).alias("is_suspended"),
            pl.lit(None, dtype=pl.Float64).alias("limit_up"),
            pl.lit(None, dtype=pl.Float64).alias("limit_down"),
            pl.lit(version_id).alias("source_snapshot_id"),
        ).sort(["instrument_id", "trade_date"])

    def _get_mixed_stock_etf_bars(
        self,
        *,
        query: BarQuery,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        stock_ids = [
            iid for iid in instrument_ids if iid not in self._etf_instrument_ids
        ]
        etf_ids = [iid for iid in instrument_ids if iid in self._etf_instrument_ids]
        parts: list[pl.DataFrame] = []
        if stock_ids:
            s_enriched = self._load_enriched_stock_subset(
                query=query,
                start=start,
                end=end,
                clock=clock,
                stock_ids=stock_ids,
                adj=adj,
            )
            if not s_enriched.is_empty():
                parts.append(s_enriched)
        if etf_ids:
            e_frame = self._load_etf_bars(
                start=start, end=end, clock=clock, instrument_ids=etf_ids, adj=adj
            )
            if not e_frame.is_empty():
                parts.append(
                    _enrich_bar_frame(
                        e_frame,
                        asset_class="etf",
                        version_id=self._lake_market.version_id("etf_bar_daily"),
                        already_adjusted=(adj != "none"),
                    )
                )
        if not parts:
            return pl.DataFrame()
        if len(parts) == 1:
            return parts[0]
        return pl.concat(parts, how="diagonal_relaxed").sort(
            ["instrument_id", "trade_date"]
        )

    def _load_enriched_stock_subset(
        self,
        *,
        query: BarQuery,
        start: date,
        end: date,
        clock: QueryClock,
        stock_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        s_frame = self._load_stock_bars(
            start=start, end=end, clock=clock, instrument_ids=stock_ids, adj=adj
        )
        s_enriched = (
            _enrich_bar_frame(
                s_frame,
                asset_class="stock",
                version_id=self._lake_market.version_id("eq_bar_daily"),
                already_adjusted=(adj != "none"),
            )
            if not s_frame.is_empty()
            else s_frame
        )
        s_has_unpriced = (
            query.with_execution_state
            and not s_enriched.is_empty()
            and "is_suspended" in s_enriched.columns
            and "close" in s_enriched.columns
            and s_enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            ).height
            > 0
        )
        has_status = (
            self._stock_status is not None and not self._stock_status.is_empty()
        )
        if query.with_execution_state and (has_status or s_has_unpriced):
            return self._attach_stock_status_and_carry_marks(
                s_enriched,
                start=start,
                end=end,
                clock=clock,
                instrument_ids=stock_ids,
                adj=adj,
            )
        return s_enriched

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return open trading days in ``[start, end]`` from Tier 2 control store."""
        calendar = self._lake_market.calendar(start, end)
        return self._lake_market.open_trading_schedule(calendar, start, end)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """Return matching instruments from Tier 2 ``instrument_master``."""
        rows = self._lake_market.reference_store.list_instruments(
            asset_class=query.asset_class,
            exchange=query.exchange,
        )
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame(
            [
                {
                    "instrument_id": row.instrument_id,
                    "vendor_code": row.vendor_code,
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
            ],
            schema={
                "instrument_id": pl.Int64,
                "vendor_code": pl.String,
                "ticker": pl.String,
                "name": pl.String,
                "asset_class": pl.String,
                "exchange": pl.String,
                "list_date": pl.String,
                "delist_date": pl.String,
            },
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
        """Return PIT financial TTM snapshot from ``fin_metric_vintages``."""
        empty_schema = {
            "instrument_id": pl.Int64,
            "roe": pl.Float64,
            "net_margin": pl.Float64,
            "eps": pl.Float64,
        }
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(
            financial_knowledge_clock(self._lake_market.reference_store, as_of_date),
            self._clock,
        )
        spine = EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": ids,
                    "trade_date": [clock.as_of_date] * len(ids),
                },
                schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
            ),
            decision_phase=clock.clock_phase,
        )
        aligned = self._lake_market.query_aligned(
            "fin_metric_vintages",
            spine=spine,
            clock=clock,
            columns=(
                "roe_ttm",
                "roe_q",
                "net_margin",
                "eps_ttm",
                "eps_q",
                "_anchor_period_end",
            ),
            vintage_spec=VintageAlignSpec(
                fiscal_lags=(0,),
                prevent_period_regression=True,
                dual_ttm_anchor=True,
                max_announcement_date=as_of_date,
            ),
        )
        populated = aligned.filter(pl.col("_anchor_period_end").is_not_null())
        if populated.is_empty():
            return pl.DataFrame(schema=empty_schema)
        return populated.with_columns(
            pl.coalesce(["roe_ttm", "roe_q"]).alias("roe"),
            pl.col("net_margin").cast(pl.Float64),
            pl.coalesce(["eps_ttm", "eps_q"]).alias("eps"),
        ).sort("instrument_id")

    def classification_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """Return PIT industry snapshot from ``ref_industry_intervals``."""
        empty_schema = {"instrument_id": pl.Int64, "sector_id": pl.String}
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(QueryClock.post_close(as_of_date), self._clock)
        spine = EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": ids,
                    "trade_date": [clock.as_of_date] * len(ids),
                },
                schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
            ),
            decision_phase=clock.clock_phase,
        )
        frame = self._lake_market.query_aligned(
            "ref_industry_intervals",
            spine=spine,
            clock=clock,
            columns=("l1_code",),
            partition_filter={"taxonomy": "sw_pit"},
        )
        populated = frame.filter(pl.col("l1_code").is_not_null())
        if populated.is_empty():
            return pl.DataFrame(schema=empty_schema)
        return populated.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("l1_code").cast(pl.String).alias("sector_id"),
        ).sort("instrument_id")
