"""Cross-table in-memory Polars panel builder strictly bounded by QueryClock."""

from __future__ import annotations

import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors.integrity import DatasetNotReadyError
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.custom_factors import ExternalAlphaSignalStorePort
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_application.etf_price_limits import etf_limit_expr
from ditto_application.factor_engine.external_signals import (
    ExternalSignalRegistryService,
)
from ditto_application.factor_engine.macro_regime import (
    MacroRegimeDimension,
    MacroRegimeSeriesResult,
    build_macro_regime_series,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig

__all__ = [
    "AssetClass",
    "FactorPanelBuilder",
    "PanelBuildRequest",
]

type AssetClass = Literal["stock", "etf"]

_EQUITY_BASE_QUERY_COLUMNS: tuple[str, ...] = (
    "instrument_id",
    "ticker",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "adj_factor",
    "adj_status",
    "up_limit",
    "down_limit",
    "is_st",
    "is_suspended",
    "is_limit_up",
    "is_limit_down",
    "is_one_word_limit",
    "board",
)
_EQUITY_DAILY_BASIC_VALUE_COLS = frozenset(
    {
        "free_float_turnover_rate",
        "volume_ratio",
        "pe",
        "pe_ttm",
        "pb",
        "ps",
        "ps_ttm",
        "dividend_yield",
        "dividend_yield_ttm",
        "total_shares",
        "float_shares",
        "free_float_shares",
        "total_market_cap",
        "float_market_cap",
    }
)
_MONEYFLOW_DEPS = frozenset(
    {
        "eq.net_amount",
        "eq.net_amount_rate",
        "eq.buy_elg_amount",
        "eq.sell_elg_amount",
        "eq.buy_lg_amount",
        "eq.sell_lg_amount",
    }
)
_CYQ_DEPS = frozenset(
    {
        "eq.winner_rate",
        "eq.hist_low_price",
        "eq.hist_high_price",
        "eq.chip_cost_p05",
        "eq.chip_cost_p15",
        "eq.chip_cost_p50",
        "eq.chip_cost_p85",
        "eq.chip_cost_p95",
        "eq.weighted_avg_cost",
    }
)
_DISCLOSURE_DELAY_DEPS = frozenset(
    {
        "delayed_disclosure_flag",
        "eq.delayed_disclosure_flag",
    }
)
_STANDARD_AUDIT_OPINION = "标准无保留意见"
_DISCLOSURE_POSTPONE_DAYS = 7
_DISCLOSURE_OVERDUE_MAX_DAYS = 180
_COMPACT_DATE_LEN = 8


def _disclosure_postpone_days(pre_d: date, raw_mod: object) -> int:
    """Return signed postponement in days from initial ``pre_date`` to revised date."""
    if not isinstance(raw_mod, str) or not raw_mod.strip():
        return 0
    revised: list[date] = []
    for token in raw_mod.replace(";", ",").replace(" ", ",").split(","):
        cleaned = token.strip().replace("-", "")
        if len(cleaned) != _COMPACT_DATE_LEN or not cleaned.isdigit():
            continue
        try:
            revised.append(date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8])))
        except ValueError:
            continue
    if not revised:
        return 0
    # Signed delta: advancing disclosure earlier (< pre_d) yields <= 0 (not delayed).
    return (max(revised) - pre_d).days


_MARGIN_DEPS = frozenset(
    {
        "eq.margin_buy_balance",
        "eq.short_sell_balance",
        "eq.margin_buy_amount",
        "eq.short_sell_volume",
        "eq.is_margin_eligible",
    }
)
_PLEDGE_DEPS = frozenset({"eq.pledge_ratio"})
_EARNINGS_SEVERE_DROP_RATE = -0.50
_PRICE_EQ_TOL = 1e-6
_YIELD_DECIMAL_THRESHOLD = 0.25


@dataclass(frozen=True, slots=True)
class _RecentEventFlagSpec:
    """Configuration for joining a recent-event minefield boolean flag."""

    dataset_key: str
    flag_col: str
    filter_expr: pl.Expr
    window_days: int = 30


@dataclass(frozen=True, slots=True)
class PanelBuildRequest:
    """Parameters for building an in-memory wide factor panel."""

    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    dependencies: tuple[str, ...] = ()
    lookback_days: int = 0
    instrument_ids: tuple[int, ...] | None = None
    mask_config: TradableMaskConfig | None = None
    include_quarantined: bool = False
    degraded_datasets_out: list[str] | None = None


def _calendar_pad_days(lookback_days: int) -> int:
    return max(30, int(lookback_days * 1.8) + 40)


class FactorPanelBuilder:
    """Assemble zero-materialization cross-table Polars panels from Lake v2."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        external_signal_store: ExternalAlphaSignalStorePort | None = None,
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._external_signal_store = external_signal_store

    @property
    def reference_store(self) -> ReferenceReaderPort:
        """Return the underlying RPO=0 security master & trading calendar reader."""
        return self._reference_store

    @property
    def catalog_store(self) -> LakeCatalogStore:
        """Return the underlying rebuildable data lake catalog store."""
        return self._catalog_store

    @property
    def external_signal_store(self) -> ExternalAlphaSignalStorePort | None:
        """Return the workstation external alpha signal registry store."""
        return self._external_signal_store

    def build_panel(self, request: PanelBuildRequest) -> pl.DataFrame:
        """Build a PIT-safe wide Polars panel covering eq/fin/etf/macro fields."""
        effective_end = min(request.end_date, request.clock.as_of_date)
        padded_start = request.start_date - timedelta(
            days=_calendar_pad_days(request.lookback_days)
        )
        if request.asset_class == "etf":
            panel = self._build_etf_base(request, padded_start, effective_end)
        else:
            panel = self._build_equity_base(request, padded_start, effective_end)

        if panel.is_empty():
            return panel

        deps = frozenset(map(normalize_dsl_column_name, request.dependencies))
        if any(dep.startswith("macro.") for dep in deps):
            panel = self._attach_macro_columns(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                deps=deps,
            )
        ext_deps = sorted(dep for dep in deps if dep.startswith("ext."))
        if ext_deps:
            panel = self._attach_external_signal_columns(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                ext_deps=ext_deps,
            )
        return panel.sort(["instrument_id", "trade_date"])

    def _attach_external_signal_columns(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        ext_deps: Sequence[str],
    ) -> pl.DataFrame:
        if self._external_signal_store is None:
            msg = "external_signal_store is required to resolve ext.* dependencies"
            raise DatasetNotReadyError(msg)
        registry = ExternalSignalRegistryService(self._external_signal_store)
        out = panel
        for dep in ext_deps:
            signal_name = dep.removeprefix("ext.")
            sig_df = registry.load_pit_signal(
                signal_name,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
            )
            out = out.join(sig_df, on=["instrument_id", "trade_date"], how="left")
        return out

    def load_macro_regime_series(
        self,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        dimension: MacroRegimeDimension = "erp",
    ) -> MacroRegimeSeriesResult:
        """Build PIT-safe daily 4-quadrant macro regime series from Lake v2."""
        return build_macro_regime_series(
            self._lake,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            dimension=dimension,
        )

    def load_market_daily_returns(
        self,
        *,
        clock: QueryClock,
        benchmark_code: str = "000300.SH",
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        """Load strictly causal 1d backward market returns bounded by QueryClock."""
        effective_end = min(end_date, clock.as_of_date)
        idx_df = self._lake.query(
            "idx_bars_daily",
            clock=clock,
            start_date=start_date,
            end_date=effective_end,
        )
        if not idx_df.is_empty() and "index_code" in idx_df.columns:
            sub = idx_df.filter(pl.col("index_code") == benchmark_code).sort(
                "trade_date"
            )
            if not sub.is_empty():
                close = pl.col("close").cast(pl.Float64, strict=False)
                prev = close.shift(1)
                return sub.select(
                    "trade_date",
                    pl.when(close.is_finite() & prev.is_finite() & (prev > 0.0))
                    .then(close / prev - 1.0)
                    .otherwise(None)
                    .alias("market_return"),
                )
        return pl.DataFrame(schema={"trade_date": pl.Date, "market_return": pl.Float64})

    def load_benchmark_close_series(
        self,
        *,
        clock: QueryClock,
        benchmark_code: str = "000300.SH",
        start_date: date,
        end_date: date,
    ) -> dict[date, float]:
        """Load PIT-safe benchmark daily close map bounded by QueryClock."""
        effective_end = min(end_date, clock.as_of_date)
        idx_df = self._lake.query(
            "idx_bars_daily",
            clock=clock,
            start_date=start_date,
            end_date=effective_end,
        )
        if (
            idx_df.is_empty()
            or "index_code" not in idx_df.columns
            or "close" not in idx_df.columns
        ):
            return {}
        sub = (
            idx_df.filter(pl.col("index_code") == benchmark_code)
            .sort("trade_date")
            .select("trade_date", pl.col("close").cast(pl.Float64, strict=False))
        )
        out: dict[date, float] = {}
        for row in sub.iter_rows(named=True):
            td = row["trade_date"]
            val = row["close"]
            if (
                isinstance(td, date)
                and val is not None
                and math.isfinite(float(val))
                and float(val) > 0.0
            ):
                out[td] = float(val)
        return out

    def load_benchmark_returns(
        self,
        *,
        clock: QueryClock,
        benchmark_code: str,
        start_date: date,
        end_date: date,
        holding_period: int = 5,
        horizons: Sequence[int] = (),
        entry_at_next_open: bool = False,
    ) -> pl.DataFrame:
        """
        Load PIT-safe forward benchmark return series across all horizons.

        ``entry_at_next_open`` measures each return from the next session's open to
        the exit close, the same window as a factor bought at that open; otherwise
        both ends are closes.
        """
        effective_end = min(end_date, clock.as_of_date)
        all_horizons = sorted({holding_period, *(h for h in horizons if h >= 1)})

        def _build_ret_frame(
            df: pl.DataFrame, price_col: str, open_col: str
        ) -> pl.DataFrame:
            p = pl.col(price_col).cast(pl.Float64, strict=False)
            if entry_at_next_open and open_col not in df.columns:
                msg = f"benchmark has no {open_col} column to align an open entry"
                raise ValueError(msg)

            def forward(h: int) -> pl.Expr:
                exit_price = p.shift(-h)
                if not entry_at_next_open:
                    return pl.when(p > 0).then(exit_price / p - 1.0).otherwise(None)
                entry_price = pl.col(open_col).cast(pl.Float64, strict=False).shift(-1)
                return (
                    pl.when((entry_price > 0) & (exit_price > 0))
                    .then(exit_price / entry_price - 1.0)
                    .otherwise(None)
                )

            exprs: list[pl.Expr] = [
                forward(holding_period).alias("benchmark_return"),
                *[forward(h).alias(f"bench_{h}") for h in all_horizons],
            ]
            return df.select("trade_date", *exprs)

        idx_df = self._lake.query(
            "idx_bars_daily",
            clock=clock,
            start_date=start_date,
            end_date=effective_end,
        )
        if not idx_df.is_empty() and "index_code" in idx_df.columns:
            sub = idx_df.filter(pl.col("index_code") == benchmark_code).sort(
                "trade_date"
            )
            if not sub.is_empty():
                return _build_ret_frame(sub, "close", "open")
        etf_df = self._lake.query(
            "etf_bars_nav_daily",
            clock=clock,
            start_date=start_date,
            end_date=effective_end,
        )
        if not etf_df.is_empty() and "ticker" in etf_df.columns:
            sub = etf_df.filter(pl.col("ticker") == benchmark_code).sort("trade_date")
            if not sub.is_empty():
                raw_adj = pl.col("adj_factor").cast(pl.Float64, strict=False)
                adj_ok = raw_adj.is_not_null() & (raw_adj > 0.0)
                if "adj_status" in sub.columns:
                    adj_ok = adj_ok & (
                        ~pl.col("adj_status")
                        .cast(pl.String)
                        .fill_null("")
                        .is_in(["MISSING", "SUSPECT_JUMP"])
                    )
                adj = pl.when(adj_ok).then(pl.col("close") * raw_adj).otherwise(None)
                adj_open = (
                    pl.when(adj_ok)
                    .then(pl.col("open").cast(pl.Float64, strict=False) * raw_adj)
                    .otherwise(None)
                )
                return _build_ret_frame(
                    sub.with_columns(adj.alias("_adj"), adj_open.alias("_adj_open")),
                    "_adj",
                    "_adj_open",
                )
        return pl.DataFrame(
            schema={
                "trade_date": pl.Date,
                "benchmark_return": pl.Float64,
                **{f"bench_{h}": pl.Float64 for h in all_horizons},
            }
        )

    def _build_etf_base(
        self,
        request: PanelBuildRequest,
        padded_start: date,
        effective_end: date,
    ) -> pl.DataFrame:
        etf = self._lake.query(
            "etf_bars_nav_daily",
            clock=request.clock,
            start_date=padded_start,
            end_date=effective_end,
            instrument_ids=request.instrument_ids,
            include_quarantined=request.include_quarantined,
        )
        if etf.is_empty():
            return etf
        etf = etf.sort(["instrument_id", "trade_date"])
        raw_fund_adj = pl.col("adj_factor").cast(pl.Float64, strict=False)
        fund_adj_ok = raw_fund_adj.is_not_null() & (raw_fund_adj > 0.0)
        if "adj_status" in etf.columns and not request.include_quarantined:
            fund_adj_ok = fund_adj_ok & (
                ~pl.col("adj_status")
                .cast(pl.String)
                .fill_null("")
                .is_in(["MISSING", "SUSPECT_JUMP"])
            )
        adj = pl.when(fund_adj_ok).then(raw_fund_adj).otherwise(None)
        adj_close = pl.col("close") * adj
        adj_open = pl.col("open") * adj
        adj_high = pl.col("high") * adj
        adj_low = pl.col("low") * adj
        vwap = (
            pl.when(pl.col("volume") > 0)
            .then((pl.col("amount") / pl.col("volume")) * adj)
            .otherwise(adj_close)
        )
        # T1.8: both domestic and QDII ETF NAVs become visible at
        # PRE_OPEN(next_trading_day(nav_available_date)), so bar D only sees
        # NAVs with nav_available_date < trade_date.
        nav_visible_today = (
            pl.col("nav_available_date").is_not_null()
            & (pl.col("nav_available_date") < pl.col("trade_date"))
            if "nav_available_date" in etf.columns
            else pl.lit(True)
        )
        lim_pct = (
            pl.col("price_limit_rate").cast(pl.Float64, strict=False).fill_null(0.10)
            if "price_limit_rate" in etf.columns
            else pl.lit(0.10)
        )
        pre_c = (
            pl.col("pre_close").cast(pl.Float64, strict=False)
            if "pre_close" in etf.columns
            else pl.lit(None, dtype=pl.Float64)
        )
        # Prefer persisted physical etf_limit columns (T1.3), falling back to rule.
        rule_lim_up, rule_lim_dn = etf_limit_expr(pre_c, lim_pct)
        etf_lim_up = (
            pl.coalesce(
                [pl.col("up_limit").cast(pl.Float64, strict=False), rule_lim_up]
            )
            if "up_limit" in etf.columns
            else rule_lim_up
        )
        etf_lim_dn = (
            pl.coalesce(
                [pl.col("down_limit").cast(pl.Float64, strict=False), rule_lim_dn]
            )
            if "down_limit" in etf.columns
            else rule_lim_dn
        )
        calc_at_up = (
            etf_lim_up.is_not_null() & (pl.col("close") >= etf_lim_up - 1e-4)
        ).fill_null(False)
        calc_at_dn = (
            etf_lim_dn.is_not_null() & (pl.col("close") <= etf_lim_dn + 1e-4)
        ).fill_null(False)
        etf_at_up = (
            pl.coalesce([pl.col("is_limit_up").cast(pl.Boolean), calc_at_up]).fill_null(
                False
            )
            if "is_limit_up" in etf.columns
            else calc_at_up
        )
        etf_at_dn = (
            pl.coalesce(
                [pl.col("is_limit_down").cast(pl.Boolean), calc_at_dn]
            ).fill_null(False)
            if "is_limit_down" in etf.columns
            else calc_at_dn
        )
        etf_one_word = (
            (pl.col("high") > 0)
            & ((pl.col("high") - pl.col("low")).abs() <= _PRICE_EQ_TOL)
            & (etf_at_up | etf_at_dn)
        ).fill_null(False)
        # Known at the 09:25 call auction, unlike is_limit_up (15:00 close).
        etf_open_at_up = (
            etf_lim_up.is_not_null() & (pl.col("open") >= etf_lim_up - 1e-4)
        ).fill_null(False)
        prev_adj_close = adj_close.forward_fill().shift(1).over("instrument_id")
        adj_ret = adj_close / prev_adj_close - 1.0
        panel = etf.with_columns(
            adj_open.alias("adj_open"),
            adj_close.alias("adj_close"),
            vwap.alias("adj_vwap"),
            adj_open.alias("etf.open"),
            adj_high.alias("etf.high"),
            adj_low.alias("etf.low"),
            adj_close.alias("etf.close"),
            pl.col("open").cast(pl.Float64, strict=False).alias("etf.raw_open"),
            pl.col("close").cast(pl.Float64, strict=False).alias("etf.raw_close"),
            vwap.alias("etf.vwap"),
            pl.col("volume").alias("etf.volume"),
            pl.col("amount").alias("etf.amount"),
            pl.when(nav_visible_today)
            .then(pl.col("nav_premium_rate"))
            .otherwise(None)
            .alias("etf.nav_premium_rate"),
            pl.col("lagged_premium_rate").alias("etf.lagged_premium_rate"),
            # ETF shares for session D are published at PRE_OPEN(D+1); mask same-day
            # share observations to the prior visible session's share values.
            pl.when(
                pl.col("share_as_of_date").is_not_null()
                & (pl.col("share_as_of_date") < pl.col("trade_date"))
            )
            .then(pl.col("fund_shares"))
            .otherwise(pl.col("fund_shares").shift(1).over("instrument_id"))
            .alias("etf.fund_shares"),
            pl.when(
                pl.col("share_as_of_date").is_not_null()
                & (pl.col("share_as_of_date") < pl.col("trade_date"))
            )
            .then(pl.col("share_change_1d"))
            .otherwise(pl.col("share_change_1d").shift(1).over("instrument_id"))
            .alias("etf.share_change_1d"),
            pl.when(
                pl.col("share_as_of_date").is_not_null()
                & (pl.col("share_as_of_date") < pl.col("trade_date"))
            )
            .then(pl.col("est_net_flow_cny"))
            .otherwise(pl.col("est_net_flow_cny").shift(1).over("instrument_id"))
            .alias("etf.est_net_flow_cny"),
            pl.when(nav_visible_today)
            .then(pl.col("unit_nav"))
            .otherwise(None)
            .alias("etf.unit_nav"),
            adj_open.alias("market.open"),
            adj_high.alias("market.high"),
            adj_low.alias("market.low"),
            adj_close.alias("market.close"),
            pl.col("volume").alias("market.volume"),
            pl.col("amount").alias("market.amount"),
            # Lag execution-time microstructure by 1 session so next_open never
            # peeks at day t's full-day amount or close.
            pl.col("amount")
            .rolling_mean(window_size=20, min_samples=1)
            .shift(1)
            .over("instrument_id")
            .alias("adv_20d"),
            adj_ret.rolling_std(window_size=20, min_samples=2)
            .shift(1)
            .over("instrument_id")
            .alias("volatility_20d"),
            adj_ret.alias("pct_change"),
            pl.col("etf_category").fill_null("ETF").alias("industry"),
            pl.col("etf_category").fill_null("ETF").alias("etf.category"),
            pl.lit(False).alias("is_st"),
            (pl.col("volume") <= 0).fill_null(False).alias("is_suspended"),
            etf_at_up.alias("is_limit_up"),
            etf_at_dn.alias("is_limit_down"),
            etf_one_word.alias("is_one_word_limit"),
            etf_open_at_up.alias("is_open_at_limit_up"),
        ).with_columns(pl.col("adv_20d").alias("etf.adv_20d"))
        return self._attach_instrument_metadata(panel)

    def _build_equity_base(
        self,
        request: PanelBuildRequest,
        padded_start: date,
        effective_end: date,
    ) -> pl.DataFrame:
        eq = self._lake.query(
            "eq_bars_daily",
            clock=request.clock,
            start_date=padded_start,
            end_date=effective_end,
            instrument_ids=request.instrument_ids,
            include_quarantined=request.include_quarantined,
            columns=_EQUITY_BASE_QUERY_COLUMNS,
        )
        if eq.is_empty():
            return eq

        eq = eq.sort(["instrument_id", "trade_date"])
        raw_eq_adj = pl.col("adj_factor").cast(pl.Float64, strict=False)
        eq_adj_ok = raw_eq_adj.is_not_null() & (raw_eq_adj > 0.0)
        if "adj_status" in eq.columns and not request.include_quarantined:
            eq_adj_ok = eq_adj_ok & (
                ~pl.col("adj_status")
                .cast(pl.String)
                .fill_null("")
                .is_in(["MISSING", "SUSPECT_JUMP"])
            )
        adj = pl.when(eq_adj_ok).then(raw_eq_adj).otherwise(None)
        adj_close = pl.col("close") * adj
        adj_open = pl.col("open") * adj
        adj_high = pl.col("high") * adj
        adj_low = pl.col("low") * adj
        vwap = (
            pl.when(pl.col("volume") > 0)
            .then((pl.col("amount") / pl.col("volume")) * adj)
            .otherwise(adj_close)
        )
        prev_adj_close = adj_close.forward_fill().shift(1).over("instrument_id")
        adj_ret = adj_close / prev_adj_close - 1.0
        panel = eq.with_columns(
            adj_open.alias("adj_open"),
            adj_close.alias("adj_close"),
            vwap.alias("adj_vwap"),
            adj_open.alias("eq.open"),
            adj_high.alias("eq.high"),
            adj_low.alias("eq.low"),
            adj_close.alias("eq.close"),
            pl.col("open").cast(pl.Float64, strict=False).alias("eq.raw_open"),
            pl.col("close").cast(pl.Float64, strict=False).alias("eq.raw_close"),
            vwap.alias("eq.vwap"),
            pl.col("volume").alias("eq.volume"),
            pl.col("amount").alias("eq.amount"),
            adj_open.alias("market.open"),
            adj_high.alias("market.high"),
            adj_low.alias("market.low"),
            adj_close.alias("market.close"),
            pl.col("volume").alias("market.volume"),
            pl.col("amount").alias("market.amount"),
            # Lag execution-time microstructure by 1 session so next_open never
            # peeks at day t's full-day amount or close.
            pl.col("amount")
            .rolling_mean(window_size=20, min_samples=1)
            .shift(1)
            .over("instrument_id")
            .alias("adv_20d"),
            adj_ret.rolling_std(window_size=20, min_samples=2)
            .shift(1)
            .over("instrument_id")
            .alias("volatility_20d"),
            adj_ret.alias("pct_change"),
            # Known at the 09:25 call auction, unlike is_limit_up (15:00 close).
            (
                pl.col("up_limit").is_not_null()
                & (pl.col("open") >= pl.col("up_limit") - _PRICE_EQ_TOL)
            )
            .fill_null(False)
            .alias("is_open_at_limit_up"),
        ).with_columns(pl.col("adv_20d").alias("eq.adv_20d"))

        deps = frozenset(map(normalize_dsl_column_name, request.dependencies))
        panel = self._attach_instrument_metadata(panel)
        panel = self._attach_daily_basic(
            panel,
            clock=request.clock,
            start_date=padded_start,
            end_date=effective_end,
            instrument_ids=request.instrument_ids,
            deps=deps,
        )
        panel = self._attach_industry(
            panel,
            clock=request.clock,
            instrument_ids=request.instrument_ids,
        )
        return self._attach_optional_equity_datasets(
            panel,
            request=request,
            padded_start=padded_start,
            effective_end=effective_end,
            deps=deps,
        )

    def _attach_optional_equity_datasets(
        self,
        panel: pl.DataFrame,
        *,
        request: PanelBuildRequest,
        padded_start: date,
        effective_end: date,
        deps: frozenset[str],
    ) -> pl.DataFrame:
        if deps & _MONEYFLOW_DEPS:
            panel = self._attach_moneyflow(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                instrument_ids=request.instrument_ids,
                deps=deps,
            )
        if deps & _CYQ_DEPS:
            panel = self._attach_cyq(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                instrument_ids=request.instrument_ids,
                deps=deps,
            )
        if deps & _MARGIN_DEPS:
            panel = self._attach_margin(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                instrument_ids=request.instrument_ids,
                deps=deps,
            )
        if deps & _PLEDGE_DEPS:
            panel = self._attach_pledge(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                instrument_ids=request.instrument_ids,
            )
        if "eq.industry_net_amount" in deps:
            panel = self._attach_industry_flow(
                panel,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
            )
        if any(dep.startswith("fin.") for dep in deps):
            panel = self._attach_financial_ttm(
                panel,
                clock=request.clock,
                instrument_ids=request.instrument_ids,
                deps=deps,
            )
        if deps & _DISCLOSURE_DELAY_DEPS:
            panel = self._attach_delayed_disclosure_flag(
                panel,
                clock=request.clock,
                instrument_ids=request.instrument_ids,
            )
        if request.mask_config is not None:
            panel = self._attach_minefield_flags(
                panel,
                clock=request.clock,
                mask_config=request.mask_config,
                instrument_ids=request.instrument_ids,
                degraded_datasets_out=request.degraded_datasets_out,
            )
        return panel

    def _attach_instrument_metadata(self, panel: pl.DataFrame) -> pl.DataFrame:
        code_col = "ticker" if "ticker" in panel.columns else "ts_code"
        instruments = self._reference_store.list_instruments()
        if not instruments:
            return panel.with_columns(
                pl.col(code_col).alias("name"),
                pl.lit(None, dtype=pl.Int64).alias("days_since_list"),
            )
        meta_rows = [
            {
                "instrument_id": inst.instrument_id,
                "name": inst.name or inst.ts_code,
                "list_date": inst.list_date,
            }
            for inst in instruments
        ]
        meta_df = pl.DataFrame(
            meta_rows,
            schema={
                "instrument_id": pl.Int64,
                "name": pl.String,
                "list_date": pl.Date,
            },
        )
        joined = panel.join(meta_df, on="instrument_id", how="left")
        return joined.with_columns(
            pl.coalesce(pl.col("name"), pl.col(code_col)).alias("name"),
            pl.when(pl.col("list_date").is_not_null())
            .then((pl.col("trade_date") - pl.col("list_date")).dt.total_days())
            .otherwise(None)
            .alias("days_since_list"),
        ).drop("list_date")

    def _attach_daily_basic(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        instrument_ids: Sequence[int] | None,
        deps: Collection[str] = (),
    ) -> pl.DataFrame:
        # Derive minimal column projection when AST dependencies are provided so
        # multi-year cold scans skip unused valuation/share columns on disk.
        basic_cols: list[str] | None = None
        if deps:
            needed = ["instrument_id", "trade_date", "float_market_cap"]
            for dep in sorted(deps):
                if dep.startswith("eq."):
                    raw_col = dep.removeprefix("eq.")
                    if (
                        raw_col in _EQUITY_DAILY_BASIC_VALUE_COLS
                        and raw_col not in needed
                    ):
                        needed.append(raw_col)
            basic_cols = needed
        basic = self._lake.query(
            "eq_valuation_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=basic_cols,
        )
        if basic.is_empty():
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("float_market_cap"),
                pl.lit(None, dtype=pl.Float64).alias("eq.float_market_cap"),
                pl.lit(None, dtype=pl.Float64).alias("eq.log_float_market_cap"),
            )
        value_cols = [
            c
            for c in basic.columns
            if c not in {"instrument_id", "trade_date", "ticker"}
        ]
        renamed = basic.select(
            "instrument_id",
            "trade_date",
            pl.col("float_market_cap").alias("float_market_cap"),
            *(pl.col(c).alias(f"eq.{c}") for c in value_cols),
        )
        joined = panel.join(renamed, on=["instrument_id", "trade_date"], how="left")
        return joined.with_columns(
            pl.when(
                pl.col("float_market_cap").is_not_null()
                & (pl.col("float_market_cap") > 0)
            )
            .then(pl.col("float_market_cap").log())
            .otherwise(None)
            .alias("eq.log_float_market_cap")
        )

    def _attach_industry(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
    ) -> pl.DataFrame:
        ind = self._lake.query_industry_history(
            clock=clock,
            instrument_ids=instrument_ids,
        )
        if ind.is_empty():
            return panel.with_columns(
                pl.lit("未分类").alias("industry"),
                pl.lit("未分类").alias("eq.industry"),
            )
        # Enforce SW_L1 for industry / eq.industry (preventing SW_L3 singular
        # neutralization matrices per local-215 D2.2).
        l1_expr = (
            pl.coalesce(["l1_name", "industry_name"])
            if "l1_name" in ind.columns
            else pl.col("industry_name")
        )
        ind_sorted = ind.select(
            "instrument_id",
            "effective_from",
            "effective_to",
            l1_expr.alias("_ind_name"),
        ).sort(["instrument_id", "effective_from"])
        panel_sorted = panel.sort(["instrument_id", "trade_date"])
        joined = panel_sorted.join_asof(
            ind_sorted,
            left_on="trade_date",
            right_on="effective_from",
            by="instrument_id",
            strategy="backward",
        )
        active = pl.col("effective_from").is_not_null() & (
            pl.col("effective_to").is_null()
            | (pl.col("trade_date") < pl.col("effective_to"))
        )
        industry_expr = (
            pl.when(active)
            .then(pl.col("_ind_name"))
            .otherwise(None)
            .fill_null("未分类")
        )
        return joined.with_columns(
            industry_expr.alias("industry"),
            industry_expr.alias("eq.industry"),
        ).drop(["effective_from", "effective_to", "_ind_name"])

    def _attach_moneyflow(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        instrument_ids: Sequence[int] | None,
        deps: Collection[str] = (),
    ) -> pl.DataFrame:
        mf_cols: list[str] | None = None
        if deps:
            needed = ["instrument_id", "trade_date", "source_caliber"]
            for dep in sorted(set(deps) & _MONEYFLOW_DEPS):
                raw_col = dep.removeprefix("eq.")
                if raw_col not in needed:
                    needed.append(raw_col)
            mf_cols = needed
        mf = self._lake.query(
            "eq_moneyflow_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=mf_cols,
        )
        if mf.is_empty():
            return panel.with_columns(
                *(
                    pl.lit(None, dtype=pl.Float64).alias(dep)
                    for dep in sorted(_MONEYFLOW_DEPS)
                    if dep not in panel.columns
                )
            )
        # Deduplicate across calibers preferring last deterministic entry
        mf_dedup = mf.sort(["instrument_id", "trade_date", "source_caliber"]).unique(
            subset=["instrument_id", "trade_date"], keep="last"
        )
        cols = [
            c
            for c in mf_dedup.columns
            if c not in {"instrument_id", "trade_date", "ticker", "source_caliber"}
        ]
        renamed = mf_dedup.select(
            "instrument_id",
            "trade_date",
            *(pl.col(c).alias(f"eq.{c}") for c in cols),
        )
        return panel.join(renamed, on=["instrument_id", "trade_date"], how="left")

    def _attach_cyq(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        instrument_ids: Sequence[int] | None,
        deps: Collection[str] = (),
    ) -> pl.DataFrame:
        cyq_cols: list[str] | None = None
        if deps:
            needed = ["instrument_id", "trade_date"]
            for dep in sorted(set(deps) & _CYQ_DEPS):
                raw_col = dep.removeprefix("eq.")
                if raw_col not in needed:
                    needed.append(raw_col)
            cyq_cols = needed
        cyq = self._lake.query(
            "eq_chip_dist_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=cyq_cols,
        )
        if cyq.is_empty():
            return panel.with_columns(
                *(
                    pl.lit(None, dtype=pl.Float64).alias(dep)
                    for dep in sorted(_CYQ_DEPS)
                    if dep not in panel.columns
                )
            )
        cols = [
            c for c in cyq.columns if c not in {"instrument_id", "trade_date", "ticker"}
        ]
        renamed = cyq.select(
            "instrument_id",
            "trade_date",
            *(pl.col(c).alias(f"eq.{c}") for c in cols),
        )
        return panel.join(renamed, on=["instrument_id", "trade_date"], how="left")

    def _attach_margin(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        instrument_ids: Sequence[int] | None,
        deps: Collection[str] = (),
    ) -> pl.DataFrame:
        margin_cols_req: list[str] | None = None
        if deps:
            needed = ["instrument_id", "trade_date"]
            for dep in sorted(set(deps) & _MARGIN_DEPS):
                raw_col = dep.removeprefix("eq.")
                if raw_col not in needed:
                    needed.append(raw_col)
            margin_cols_req = needed
        margin_rows = self._lake.query(
            "eq_margin_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=margin_cols_req,
        )
        if margin_rows.is_empty():
            return panel.with_columns(
                *(
                    pl.lit(
                        None,
                        dtype=pl.Boolean
                        if dep == "eq.is_margin_eligible"
                        else pl.Float64,
                    ).alias(dep)
                    for dep in sorted(_MARGIN_DEPS)
                    if dep not in panel.columns
                )
            )
        out = panel.sort(["instrument_id", "trade_date"])
        margin_cols = [
            c
            for c in (
                "margin_buy_balance",
                "short_sell_balance",
                "margin_buy_amount",
                "short_sell_volume",
                "is_margin_eligible",
            )
            if c in margin_rows.columns
        ]
        if margin_cols:
            m_agg = (
                margin_rows.group_by(["instrument_id", "trade_date"])
                .agg(
                    *(
                        pl.col(c).drop_nulls().last().alias(f"eq.{c}")
                        for c in margin_cols
                    )
                )
                .rename({"trade_date": "_margin_date"})
                .sort(["instrument_id", "_margin_date"])
            )
            out = out.join_asof(
                m_agg,
                left_on="trade_date",
                right_on="_margin_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
            ).drop("_margin_date")
        missing_margin = [dep for dep in sorted(_MARGIN_DEPS) if dep not in out.columns]
        if missing_margin:
            out = out.with_columns(
                *(
                    pl.lit(
                        None,
                        dtype=pl.Boolean
                        if dep == "eq.is_margin_eligible"
                        else pl.Float64,
                    ).alias(dep)
                    for dep in missing_margin
                )
            )
        return out

    def _attach_pledge(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        instrument_ids: Sequence[int] | None,
    ) -> pl.DataFrame:
        pledge_rows = self._lake.query(
            "corp_equity_pledge_weekly",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=("instrument_id", "trade_date", "pledge_ratio"),
        )
        if pledge_rows.is_empty() or "pledge_ratio" not in pledge_rows.columns:
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.pledge_ratio")
            )
        p_agg = (
            pledge_rows.group_by(["instrument_id", "trade_date"])
            .agg(pl.col("pledge_ratio").drop_nulls().last().alias("eq.pledge_ratio"))
            .rename({"trade_date": "_pledge_date"})
            .sort(["instrument_id", "_pledge_date"])
        )
        return (
            panel.sort(["instrument_id", "trade_date"])
            .join_asof(
                p_agg,
                left_on="trade_date",
                right_on="_pledge_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
            )
            .drop("_pledge_date")
        )

    def _attach_industry_flow(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        """Aggregate visible ``eq_moneyflow_daily`` by PIT Shenwan L1 members."""
        mf = self._lake.query(
            "eq_moneyflow_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            columns=(
                "instrument_id",
                "trade_date",
                "source_caliber",
                "net_amount",
                "buy_elg_amount",
                "sell_elg_amount",
                "buy_lg_amount",
                "sell_lg_amount",
                "buy_md_amount",
                "sell_md_amount",
                "buy_sm_amount",
                "sell_sm_amount",
            ),
        )
        ind = self._lake.query_industry_history(clock=clock)
        if mf.is_empty() or ind.is_empty():
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.industry_net_amount")
            )
        mf_dedup = mf.sort(["instrument_id", "trade_date", "source_caliber"]).unique(
            subset=["instrument_id", "trade_date"], keep="last"
        )
        l1_expr = (
            pl.coalesce(["l1_name", "industry_name"])
            if "l1_name" in ind.columns
            else pl.col("industry_name")
        )
        ind_sorted = ind.select(
            "instrument_id",
            "effective_from",
            "effective_to",
            l1_expr.alias("_sw_ind_name"),
        ).sort(["instrument_id", "effective_from"])
        mf_with_ind = (
            mf_dedup.sort(["instrument_id", "trade_date"])
            .join_asof(
                ind_sorted,
                left_on="trade_date",
                right_on="effective_from",
                by="instrument_id",
                strategy="backward",
            )
            .filter(
                pl.col("effective_from").is_not_null()
                & (
                    pl.col("effective_to").is_null()
                    | (pl.col("trade_date") < pl.col("effective_to"))
                )
            )
        )
        if mf_with_ind.is_empty():
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.industry_net_amount")
            )
        eq_amt = self._lake.query(
            "eq_bars_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            columns=("instrument_id", "trade_date", "amount"),
        )
        if not eq_amt.is_empty() and "amount" in eq_amt.columns:
            amt_slim = eq_amt.select(
                "instrument_id", "trade_date", pl.col("amount").alias("_eq_amount")
            ).unique(subset=["instrument_id", "trade_date"], keep="last")
            mf_with_ind = mf_with_ind.join(
                amt_slim, on=["instrument_id", "trade_date"], how="left"
            )
        else:
            mf_with_ind = mf_with_ind.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("_eq_amount")
            )

        # Fallback turnover from 8-tier moneyflow when equity_daily.amount is null
        tier_turnover = 0.5 * (
            pl.col("buy_elg_amount").fill_null(0.0)
            + pl.col("sell_elg_amount").fill_null(0.0)
            + pl.col("buy_lg_amount").fill_null(0.0)
            + pl.col("sell_lg_amount").fill_null(0.0)
            + pl.col("buy_md_amount").fill_null(0.0)
            + pl.col("sell_md_amount").fill_null(0.0)
            + pl.col("buy_sm_amount").fill_null(0.0)
            + pl.col("sell_sm_amount").fill_null(0.0)
        )
        eff_amt = pl.coalesce([pl.col("_eq_amount"), tier_turnover])
        ind_flow = (
            mf_with_ind.with_columns(eff_amt.alias("_eff_amount"))
            .group_by(["trade_date", "_sw_ind_name"])
            .agg(
                pl.col("net_amount").sum().alias("_sum_net"),
                pl.col("_eff_amount").sum().alias("_sum_amt"),
            )
            .with_columns(
                pl.when(pl.col("_sum_amt") > 0.0)
                .then(pl.col("_sum_net") / pl.col("_sum_amt"))
                .otherwise(None)
                .cast(pl.Float64)
                .alias("eq.industry_net_amount")
            )
            .select(
                "trade_date",
                pl.col("_sw_ind_name").alias("industry"),
                "eq.industry_net_amount",
            )
        )
        return panel.join(ind_flow, on=["trade_date", "industry"], how="left")

    def _attach_financial_ttm(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        deps: Collection[str],
    ) -> pl.DataFrame:
        fin = self._lake.query(
            "fin_metrics_ttm",
            clock=clock,
            instrument_ids=instrument_ids,
        )
        requested_cols = sorted(
            dep.removeprefix("fin.") for dep in deps if dep.startswith("fin.")
        )
        if fin.is_empty():
            return panel.with_columns(
                *(
                    pl.lit(None, dtype=pl.Float64).alias(f"fin.{col}")
                    for col in requested_cols
                )
            )
        available_cols = [c for c in requested_cols if c in fin.columns]
        missing_cols = [c for c in requested_cols if c not in fin.columns]
        fin_clean = (
            fin.filter(pl.col("available_date").is_not_null())
            .sort(["instrument_id", "available_date", "period_end_date"])
            .unique(subset=["instrument_id", "available_date"], keep="last")
            .select(
                "instrument_id",
                "available_date",
                *(pl.col(c).alias(f"fin.{c}") for c in available_cols),
            )
            .sort(["instrument_id", "available_date"])
        )
        joined = panel.sort(["instrument_id", "trade_date"]).join_asof(
            fin_clean,
            left_on="trade_date",
            right_on="available_date",
            by="instrument_id",
            strategy="backward",
        )
        if "available_date" in joined.columns:
            joined = joined.drop("available_date")
        if missing_cols:
            joined = joined.with_columns(
                *(
                    pl.lit(None, dtype=pl.Float64).alias(f"fin.{col}")
                    for col in missing_cols
                )
            )
        return joined

    def _check_minefield_dataset_ready(
        self,
        dataset_key: str,
        *,
        events: pl.DataFrame,
        degraded_datasets_out: list[str] | None,
    ) -> bool:
        """Enforce Unknown != False on minefield event tables before building masks."""
        wm = self._catalog_store.get_watermark(dataset_key)
        if wm is not None and wm.status == "failed":
            is_ready = False
        elif not events.is_empty():
            is_ready = True
        else:
            is_ready = wm is not None and wm.row_count > 0
        if is_ready:
            return True
        if degraded_datasets_out is not None:
            if dataset_key not in degraded_datasets_out:
                degraded_datasets_out.append(dataset_key)
            return False
        reason = (
            "no watermark"
            if wm is None
            else f"status={wm.status!r}, row_count={wm.row_count}"
        )
        msg = (
            f"Minefield dependency dataset {dataset_key!r} is not ready ({reason}); "
            "refusing to emit fake-safe all-False exclusion mask"
        )
        raise DatasetNotReadyError(msg)

    def _attach_minefield_flags(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        mask_config: TradableMaskConfig,
        instrument_ids: Sequence[int] | None,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        out = panel
        if mask_config.exclude_recent_unlock_30d:
            out = self._join_recent_event_flag(
                out,
                spec=_RecentEventFlagSpec(
                    dataset_key="corp_share_unlock_events",
                    flag_col="has_recent_unlock_30d",
                    filter_expr=pl.lit(True),
                    window_days=30,
                ),
                clock=clock,
                instrument_ids=instrument_ids,
                degraded_datasets_out=degraded_datasets_out,
            )
        if mask_config.exclude_recent_holder_reduce_30d:
            out = self._join_holder_reduction_flag(
                out,
                clock=clock,
                instrument_ids=instrument_ids,
                window_days=30,
                degraded_datasets_out=degraded_datasets_out,
            )
        if mask_config.exclude_recent_earnings_loss_30d:
            out = self._join_recent_event_flag(
                out,
                spec=_RecentEventFlagSpec(
                    dataset_key="fin_earnings_events",
                    flag_col="has_recent_earnings_loss_30d",
                    filter_expr=(
                        (pl.col("net_profit_min") < 0)
                        | (pl.col("net_profit_yoy_min") < _EARNINGS_SEVERE_DROP_RATE)
                        | (pl.col("net_profit_parent") < 0)
                    ).fill_null(False),
                    window_days=30,
                ),
                clock=clock,
                instrument_ids=instrument_ids,
                degraded_datasets_out=degraded_datasets_out,
            )
        if mask_config.exclude_non_standard_audit:
            out = self._join_non_standard_audit_flag(
                out,
                clock=clock,
                instrument_ids=instrument_ids,
                degraded_datasets_out=degraded_datasets_out,
            )
        return out

    def _join_non_standard_audit_flag(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        events = self._lake.query(
            "fin_earnings_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
        if not self._check_minefield_dataset_ready(
            "fin_earnings_events",
            events=events,
            degraded_datasets_out=degraded_datasets_out,
        ):
            return panel
        if events.is_empty() or "audit_result" not in events.columns:
            return panel.with_columns(pl.lit(False).alias("has_non_standard_audit"))
        audits = (
            events.filter(
                (pl.col("event_type") == "audit")
                & pl.col("ann_date").is_not_null()
                & pl.col("audit_result").is_not_null()
            )
            .sort(["instrument_id", "ann_date", "period_end_date"])
            .unique(subset=["instrument_id", "ann_date"], keep="last")
            .select(
                "instrument_id",
                pl.col("ann_date").alias("_audit_ann"),
                pl.col("audit_result")
                .cast(pl.String)
                .str.strip_chars()
                .alias("_audit_result"),
            )
            .sort(["instrument_id", "_audit_ann"])
        )
        if audits.is_empty():
            return panel.with_columns(pl.lit(False).alias("has_non_standard_audit"))
        joined = panel.sort(["instrument_id", "trade_date"]).join_asof(
            audits,
            left_on="trade_date",
            right_on="_audit_ann",
            by="instrument_id",
            strategy="backward",
            allow_exact_matches=False,
        )
        is_non_std = (
            pl.col("_audit_result").is_not_null()
            & (pl.col("_audit_result") != "")
            & (pl.col("_audit_result") != _STANDARD_AUDIT_OPINION)
        )
        return joined.with_columns(is_non_std.alias("has_non_standard_audit")).drop(
            ["_audit_ann", "_audit_result"]
        )

    def _attach_delayed_disclosure_flag(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
    ) -> pl.DataFrame:
        events = self._lake.query(
            "fin_earnings_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
        discs = (
            events.filter(
                (pl.col("event_type") == "disclosure")
                & pl.col("ann_date").is_not_null()
                & pl.col("pre_date").is_not_null()
            )
            if not events.is_empty() and "pre_date" in events.columns
            else pl.DataFrame()
        )
        disc_rows: list[dict[str, object]] = []
        if not discs.is_empty():
            for row in discs.select(
                "instrument_id",
                "period_end_date",
                "ann_date",
                "pre_date",
                *(c for c in ("actual_date", "modify_date") if c in discs.columns),
            ).iter_rows(named=True):
                pre_d = row.get("pre_date")
                if not isinstance(pre_d, date):
                    continue
                disc_rows.append(
                    {
                        "instrument_id": int(row["instrument_id"]),
                        "_disc_end": row.get("period_end_date"),
                        "_disc_ann": row.get("ann_date"),
                        "_disc_pre": pre_d,
                        "_disc_actual": row.get("actual_date"),
                        "_postpone_days": _disclosure_postpone_days(
                            pre_d, row.get("modify_date")
                        ),
                    }
                )
        if not disc_rows:
            return panel.with_columns(
                pl.lit(False).alias("delayed_disclosure_flag"),
                pl.lit(False).alias("eq.delayed_disclosure_flag"),
            )
        disc_df = pl.DataFrame(
            disc_rows,
            schema={
                "instrument_id": pl.Int64,
                "_disc_end": pl.Date,
                "_disc_ann": pl.Date,
                "_disc_pre": pl.Date,
                "_disc_actual": pl.Date,
                "_postpone_days": pl.Int64,
            },
        )
        panel_keys = panel.select("instrument_id", "trade_date").unique()
        visible_pairs = panel_keys.join(
            disc_df, on="instrument_id", how="inner"
        ).filter(pl.col("_disc_ann") < pl.col("trade_date"))
        if visible_pairs.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("delayed_disclosure_flag"),
                pl.lit(False).alias("eq.delayed_disclosure_flag"),
            )
        first_pre_by_period = (
            visible_pairs.sort("_disc_ann")
            .group_by(["instrument_id", "trade_date", "_disc_end"])
            .agg(
                pl.col("_disc_pre").first().alias("_first_visible_pre"),
                pl.col("_disc_pre").last().alias("_latest_visible_pre"),
            )
            .with_columns(
                (pl.col("_latest_visible_pre") - pl.col("_first_visible_pre"))
                .dt.total_days()
                .alias("_multi_row_postpone_days")
            )
            .select(
                "instrument_id",
                "trade_date",
                "_disc_end",
                "_multi_row_postpone_days",
            )
        )
        visible_pairs = visible_pairs.join(
            first_pre_by_period,
            on=["instrument_id", "trade_date", "_disc_end"],
            how="left",
            nulls_equal=True,
        )
        # PIT visibility: actual_date is only known on trade_date when
        # actual_date < trade_date. For in-place Tushare modify_date (which
        # carries no modification announcement date), fail closed until
        # trade_date > _disc_pre so April postponements never leak into Feb.
        known_actual = pl.when(
            pl.col("_disc_actual").is_not_null()
            & (pl.col("_disc_actual") < pl.col("trade_date"))
        ).then(pl.col("_disc_actual"))
        within_filing_cycle = pl.col("_disc_end").is_null() | (
            (pl.col("trade_date") - pl.col("_disc_end")).dt.total_days()
            <= _DISCLOSURE_OVERDUE_MAX_DAYS
        )
        overdue = (
            known_actual.is_null()
            & (pl.col("trade_date") > pl.col("_disc_pre"))
            & within_filing_cycle
        )
        postponed_causal = (
            known_actual.is_null()
            & within_filing_cycle
            & (
                (
                    pl.col("_multi_row_postpone_days").fill_null(0)
                    >= _DISCLOSURE_POSTPONE_DAYS
                )
                | (
                    (pl.col("_postpone_days") >= _DISCLOSURE_POSTPONE_DAYS)
                    & (pl.col("trade_date") > pl.col("_disc_pre"))
                )
            )
        )
        hits = (
            visible_pairs.filter((overdue | postponed_causal).fill_null(False))
            .select("instrument_id", "trade_date")
            .unique()
            .with_columns(pl.lit(True).alias("delayed_disclosure_flag"))
        )
        if hits.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("delayed_disclosure_flag"),
                pl.lit(False).alias("eq.delayed_disclosure_flag"),
            )
        return panel.join(
            hits, on=["instrument_id", "trade_date"], how="left"
        ).with_columns(
            pl.col("delayed_disclosure_flag").fill_null(False),
            pl.col("delayed_disclosure_flag")
            .fill_null(False)
            .alias("eq.delayed_disclosure_flag"),
        )

    def _join_holder_reduction_flag(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        window_days: int = 30,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        events = self._lake.query(
            "corp_insider_trade_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
        if not self._check_minefield_dataset_ready(
            "corp_insider_trade_events",
            events=events,
            degraded_datasets_out=degraded_datasets_out,
        ):
            return panel
        if events.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("has_recent_holder_reduce_30d")
            )
        classified = classify_holder_trade_stage(events)
        dir_upper = (
            pl.col("trade_direction")
            .cast(pl.String)
            .str.strip_chars()
            .str.to_uppercase()
        )
        is_reduction = dir_upper.is_in(["DECREASE", "DE", "SELL"]) | pl.col(
            "trade_direction"
        ).cast(pl.String).str.contains("减")
        reductions = classified.filter(
            pl.col("ann_date").is_not_null()
            & is_reduction.fill_null(False)
            & pl.col("trade_stage").is_in(["plan", "actual"])
        )
        if reductions.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("has_recent_holder_reduce_30d")
            )

        ev_cols = [
            pl.col("instrument_id"),
            pl.col("ann_date").cast(pl.Date).alias("_ev_ann"),
            pl.col("trade_stage").alias("_ev_stage"),
            (
                pl.col("begin_date").cast(pl.Date).alias("_ev_begin")
                if "begin_date" in reductions.columns
                else pl.lit(None, dtype=pl.Date).alias("_ev_begin")
            ),
            (
                pl.col("close_date").cast(pl.Date).alias("_ev_close")
                if "close_date" in reductions.columns
                else pl.lit(None, dtype=pl.Date).alias("_ev_close")
            ),
        ]
        ev_slim = reductions.select(ev_cols)
        panel_keys = panel.select("instrument_id", "trade_date").unique()
        pairs = panel_keys.join(ev_slim, on="instrument_id", how="inner")
        if pairs.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("has_recent_holder_reduce_30d")
            )

        eff_actual_close = pl.coalesce([pl.col("_ev_close"), pl.col("_ev_ann")])
        # PIT visibility per panel trade_date: announcement is knowable from
        # PRE_OPEN(next_trading_day(ann_date)), i.e. strictly ann_date < trade_date.
        visible_at_bar = pl.col("_ev_ann") < pl.col("trade_date")
        plan_active = (
            (pl.col("_ev_stage") == "plan")
            & pl.col("_ev_close").is_not_null()
            & (pl.col("trade_date") <= pl.col("_ev_close"))
            & (
                pl.col("_ev_begin").is_null()
                | (
                    (pl.col("_ev_begin") - pl.col("trade_date")).dt.total_days()
                    <= window_days
                )
            )
        )
        actual_active = (
            (pl.col("_ev_stage") == "actual")
            & eff_actual_close.is_not_null()
            & ((pl.col("trade_date") - eff_actual_close).dt.total_days() <= window_days)
        )
        hits = (
            pairs.filter(
                visible_at_bar & (plan_active | actual_active).fill_null(False)
            )
            .select("instrument_id", "trade_date")
            .unique()
            .with_columns(pl.lit(True).alias("has_recent_holder_reduce_30d"))
        )
        if hits.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("has_recent_holder_reduce_30d")
            )
        return panel.join(
            hits, on=["instrument_id", "trade_date"], how="left"
        ).with_columns(pl.col("has_recent_holder_reduce_30d").fill_null(False))

    def _join_recent_event_flag(
        self,
        panel: pl.DataFrame,
        *,
        spec: _RecentEventFlagSpec,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        events = self._lake.query(
            spec.dataset_key,
            clock=clock,
            instrument_ids=instrument_ids,
        )
        if not self._check_minefield_dataset_ready(
            spec.dataset_key,
            events=events,
            degraded_datasets_out=degraded_datasets_out,
        ):
            return panel
        if events.is_empty():
            return panel.with_columns(pl.lit(False).alias(spec.flag_col))
        ev_filtered = (
            events.filter(pl.col("ann_date").is_not_null() & spec.filter_expr)
            .select("instrument_id", pl.col("ann_date").alias("_ev_ann"))
            .unique()
            .sort(["instrument_id", "_ev_ann"])
        )
        if ev_filtered.is_empty():
            return panel.with_columns(pl.lit(False).alias(spec.flag_col))
        joined = panel.sort(["instrument_id", "trade_date"]).join_asof(
            ev_filtered,
            left_on="trade_date",
            right_on="_ev_ann",
            by="instrument_id",
            strategy="backward",
            allow_exact_matches=False,
        )
        is_recent = pl.col("_ev_ann").is_not_null() & (
            (pl.col("trade_date") - pl.col("_ev_ann")).dt.total_days()
            <= spec.window_days
        )
        return joined.with_columns(is_recent.alias(spec.flag_col)).drop("_ev_ann")

    def _attach_macro_columns(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        deps: Collection[str],
    ) -> pl.DataFrame:
        macro_frame = panel.select("trade_date").unique().sort("trade_date")
        if "macro.cn_10y" in deps or "macro.csi300_erp" in deps:
            macro_frame = self._join_cn_10y(macro_frame, clock, start_date, end_date)
        if "macro.us_10y" in deps:
            macro_frame = self._join_us_10y(macro_frame, clock, start_date, end_date)
        if "macro.csi300_erp" in deps:
            macro_frame = self._join_csi300_erp(
                macro_frame, clock, start_date, end_date
            )
        for dep, product in (
            ("macro.im_basis_ann", "IM"),
            ("macro.ic_basis_ann", "IC"),
        ):
            if dep in deps:
                macro_frame = self._join_futures_basis(
                    macro_frame, dep, product, clock, start_date, end_date
                )
        return panel.join(macro_frame, on="trade_date", how="left")

    def _join_cn_10y(
        self,
        macro_frame: pl.DataFrame,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        cn = self._lake.query(
            "macro_cn_indicators_pit",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
        )
        cn_sort_cols = [
            c for c in ("_m_date", "obs_date", "period_end") if c in cn.columns
        ]
        cn_10y = (
            cn.filter(
                pl.col("indicator_code")
                .str.to_lowercase()
                .is_in(["cn_10y", "cn_bond_10y", "cn_bond_yield_10y", "cgb_10y"])
            )
            .with_columns(pl.col("available_date").alias("_m_date"))
            .drop_nulls("_m_date")
            .sort(["_m_date", *(c for c in cn_sort_cols if c != "_m_date")])
            .unique(subset=["_m_date"], keep="last")
            .select(
                "_m_date",
                pl.when(pl.col("value").cast(pl.Float64, strict=False).abs() > 1.0)
                .then(pl.col("value").cast(pl.Float64, strict=False) / 100.0)
                .otherwise(pl.col("value").cast(pl.Float64, strict=False))
                .alias("macro.cn_10y"),
            )
            .sort("_m_date")
        )
        if cn_10y.is_empty():
            return macro_frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("macro.cn_10y")
            )
        return macro_frame.join_asof(
            cn_10y, left_on="trade_date", right_on="_m_date", strategy="backward"
        ).drop("_m_date")

    def _join_us_10y(
        self,
        macro_frame: pl.DataFrame,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        fred = self._lake.query(
            "macro_us_indicators_pit",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
        )
        us_sort_cols = [c for c in ("obs_date", "realtime_start") if c in fred.columns]
        us_10y = (
            fred.filter(
                pl.col("series_id").is_in(["DGS10", "GS10"])
                | pl.col("indicator_code")
                .str.to_lowercase()
                .is_in(["us_10y", "dgs10", "us_bond_yield_10y"])
            )
            .with_columns(
                pl.max_horizontal(
                    pl.col("obs_date").cast(pl.Date),
                    pl.col("realtime_start").cast(pl.Date),
                ).alias("_m_date")
            )
            .drop_nulls("_m_date")
            .sort(["_m_date", *us_sort_cols])
            .unique(subset=["_m_date"], keep="last")
            .select(
                "_m_date",
                pl.when(
                    pl.col("value").cast(pl.Float64, strict=False).abs()
                    > _YIELD_DECIMAL_THRESHOLD
                )
                .then(pl.col("value").cast(pl.Float64, strict=False) / 100.0)
                .otherwise(pl.col("value").cast(pl.Float64, strict=False))
                .alias("macro.us_10y"),
            )
            .sort("_m_date")
        )
        if us_10y.is_empty():
            return macro_frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("macro.us_10y")
            )
        return macro_frame.join_asof(
            us_10y,
            left_on="trade_date",
            right_on="_m_date",
            strategy="backward",
            allow_exact_matches=False,
        ).drop("_m_date")

    def _join_csi300_erp(
        self,
        macro_frame: pl.DataFrame,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        val = self._lake.query(
            "idx_valuation_daily", clock=clock, start_date=start_date, end_date=end_date
        )
        csi300 = (
            val.filter(pl.col("index_code") == "000300.SH")
            .select(
                pl.col("trade_date").alias("_m_date"),
                pl.when(pl.col("pe_ttm") > 0)
                .then(1.0 / pl.col("pe_ttm"))
                .otherwise(None)
                .alias("_ey"),
            )
            .drop_nulls("_m_date")
            .unique(subset=["_m_date"], keep="last")
            .sort("_m_date")
        )
        if csi300.is_empty():
            return macro_frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("macro.csi300_erp")
            )
        return (
            macro_frame.join_asof(
                csi300,
                left_on="trade_date",
                right_on="_m_date",
                strategy="backward",
                allow_exact_matches=False,
            )
            .with_columns(
                (pl.col("_ey") - pl.col("macro.cn_10y")).alias("macro.csi300_erp")
            )
            .drop(["_m_date", "_ey"])
        )

    def _join_futures_basis(
        self,
        macro_frame: pl.DataFrame,
        dep: str,
        product: str,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        basis = self._lake.query(
            "fut_index_basis_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
        )
        prod = (
            basis.filter(pl.col("product") == product)
            .group_by("trade_date")
            .agg(pl.col("annualized_basis_rate").mean().alias(dep))
            .rename({"trade_date": "_m_date"})
            .sort("_m_date")
        )
        if prod.is_empty():
            return macro_frame.with_columns(pl.lit(None, dtype=pl.Float64).alias(dep))
        return macro_frame.join_asof(
            prod, left_on="trade_date", right_on="_m_date", strategy="backward"
        ).drop("_m_date")
