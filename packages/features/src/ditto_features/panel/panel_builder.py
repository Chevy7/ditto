"""Cross-table in-memory Polars panel builder strictly bounded by QueryClock."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

import polars as pl
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_features.custom_factors import ExternalAlphaSignalStorePort
from ditto_features.errors import PanelDatasetNotReadyError
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.panel.etf_price_limits import etf_limit_expr
from ditto_features.panel.external_signals import (
    ExternalSignalRegistryService,
)
from ditto_features.panel.macro_regime import (
    MacroRegimeDimension,
    MacroRegimeSeriesResult,
    build_macro_regime_series,
)
from ditto_features.panel.ports import FactorCatalogPort, FactorLakePort
from ditto_features.panel.tradable_mask import TradableMaskConfig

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
_OPEN_ENDED_DATE: Final[date] = date(9999, 12, 31)
_CN_10Y_CODES: Final[tuple[str, ...]] = (
    "CN_BOND_YIELD_10Y",
    "cn_10y",
    "cn_bond_10y",
    "cn_bond_yield_10y",
    "cgb_10y",
)
_US_10Y_SERIES_FILTERS: Final[tuple[tuple[str, str], ...]] = (
    ("series_id", "DGS10"),
    ("series_id", "GS10"),
    ("indicator_code", "US_BOND_YIELD_10Y"),
    ("indicator_code", "us_10y"),
)


def _interval_any_on_panel(
    panel: pl.DataFrame,
    intervals: Sequence[tuple[int, date, date]],
    *,
    flag_col: str,
) -> pl.DataFrame:
    """
    Map per-instrument half-open ``[eff_from, eff_to)`` intervals onto ``panel``.

    Uses ``O(N_panel + N_intervals)`` sparse difference-array prefix sums and
    backward ``join_asof`` — completely avoiding Cartesian ``panel × events`` joins.
    """
    if panel.is_empty() or not intervals:
        return panel.with_columns(pl.lit(False, dtype=pl.Boolean).alias(flag_col))

    grid_dates = panel.get_column("trade_date").unique().sort().to_list()
    if not grid_dates:
        return panel.with_columns(pl.lit(False, dtype=pl.Boolean).alias(flag_col))

    delta_inst: list[int] = []
    delta_idx: list[int] = []
    delta_val: list[int] = []
    for iid, eff_from, eff_to in intervals:
        if eff_from >= eff_to:
            continue
        lo = bisect_left(grid_dates, eff_from)
        hi = bisect_left(grid_dates, eff_to)
        if lo >= hi:
            continue
        delta_inst.append(iid)
        delta_idx.append(lo)
        delta_val.append(1)
        delta_inst.append(iid)
        delta_idx.append(hi)
        delta_val.append(-1)

    if not delta_inst:
        return panel.with_columns(pl.lit(False, dtype=pl.Boolean).alias(flag_col))

    step = (
        pl.DataFrame(
            {
                "instrument_id": delta_inst,
                "_idx": delta_idx,
                "_delta": delta_val,
            },
            schema={
                "instrument_id": pl.Int64,
                "_idx": pl.Int64,
                "_delta": pl.Int64,
            },
        )
        .group_by(["instrument_id", "_idx"])
        .agg(pl.col("_delta").sum().alias("_delta"))
        .sort(["instrument_id", "_idx"])
        .with_columns(
            (pl.col("_delta").cum_sum().over("instrument_id") > 0).alias(flag_col)
        )
        .select("instrument_id", "_idx", flag_col)
        .sort(["instrument_id", "_idx"])
    )

    date_to_idx = pl.DataFrame(
        {"trade_date": grid_dates, "_date_idx": list(range(len(grid_dates)))},
        schema={"trade_date": pl.Date, "_date_idx": pl.Int64},
    )
    indexed = (
        panel.with_row_index("_panel_row_id")
        .join(date_to_idx, on="trade_date", how="left")
        .sort(["instrument_id", "_date_idx"])
    )
    joined = (
        indexed.join_asof(
            step,
            left_on="_date_idx",
            right_on="_idx",
            by="instrument_id",
            strategy="backward",
        )
        .sort("_panel_row_id")
        .drop(["_panel_row_id", "_date_idx", "_idx"])
        .with_columns(pl.col(flag_col).fill_null(False).cast(pl.Boolean))
    )
    return joined


def _build_holder_reduction_intervals(
    reductions: pl.DataFrame,
    *,
    window_days: int,
) -> list[tuple[int, date, date]]:
    """Build half-open ``[eff_from, eff_to)`` intervals for holder reductions."""
    sel_cols = [
        "instrument_id",
        "available_date",
        "ann_date",
        "trade_stage",
        *(
            c
            for c in ("begin_date", "close_date", "superseded_date")
            if c in reductions.columns
        ),
    ]
    intervals: list[tuple[int, date, date]] = []
    for row in reductions.select(sel_cols).iter_rows(named=True):
        iid = int(row["instrument_id"])
        avail = row.get("available_date")
        if not isinstance(avail, date):
            continue
        sup_raw = row.get("superseded_date")
        sup_end = sup_raw if isinstance(sup_raw, date) else _OPEN_ENDED_DATE
        stage = str(row.get("trade_stage") or "")
        begin_d = row.get("begin_date")
        close_d = row.get("close_date")
        ann_d = row.get("ann_date")
        if stage == "plan" and isinstance(close_d, date):
            eff_from = (
                max(avail, begin_d - timedelta(days=window_days))
                if isinstance(begin_d, date)
                else avail
            )
            eff_to = min(close_d + timedelta(days=1), sup_end)
            if eff_from < eff_to:
                intervals.append((iid, eff_from, eff_to))
        elif stage == "actual":
            eff_close = (
                close_d
                if isinstance(close_d, date)
                else (ann_d if isinstance(ann_d, date) else None)
            )
            if eff_close is not None:
                eff_to = min(eff_close + timedelta(days=window_days + 1), sup_end)
                if avail < eff_to:
                    intervals.append((iid, avail, eff_to))
    return intervals


def _build_delayed_disclosure_intervals(
    discs: pl.DataFrame,
) -> list[tuple[int, date, date]]:
    """Build half-open delayed-disclosure intervals from active disclosure rows."""
    by_period: dict[tuple[int, date | None], list[dict[str, object]]] = defaultdict(
        list
    )
    sel = [
        "instrument_id",
        "period_end_date",
        "available_date",
        "pre_date",
        *(
            c
            for c in ("actual_date", "modify_date", "superseded_date")
            if c in discs.columns
        ),
    ]
    for row in (
        discs.sort(["instrument_id", "available_date"])
        .select(sel)
        .iter_rows(named=True)
    ):
        if not isinstance(row.get("pre_date"), date) or not isinstance(
            row.get("available_date"), date
        ):
            continue
        pe = row.get("period_end_date")
        key = (int(row["instrument_id"]), pe if isinstance(pe, date) else None)
        by_period[key].append(row)

    intervals: list[tuple[int, date, date]] = []
    for (iid, pe), rows in by_period.items():
        cycle_end = (
            pe + timedelta(days=_DISCLOSURE_OVERDUE_MAX_DAYS + 1)
            if pe is not None
            else _OPEN_ENDED_DATE
        )
        first_pre = rows[0]["pre_date"]
        if not isinstance(first_pre, date):
            continue
        for row in rows:
            avail = row["available_date"]
            pre_d = row["pre_date"]
            if not isinstance(avail, date) or not isinstance(pre_d, date):
                continue
            act = row.get("actual_date")
            act_end = (
                act + timedelta(days=1) if isinstance(act, date) else _OPEN_ENDED_DATE
            )
            sup_raw = row.get("superseded_date")
            sup_end = sup_raw if isinstance(sup_raw, date) else _OPEN_ENDED_DATE
            hi = min(cycle_end, act_end, sup_end)
            overdue_lo = max(avail, pre_d + timedelta(days=1))
            if overdue_lo < hi:
                intervals.append((iid, overdue_lo, hi))
            if (pre_d - first_pre).days >= _DISCLOSURE_POSTPONE_DAYS and avail < hi:
                intervals.append((iid, avail, hi))
            if (
                _disclosure_postpone_days(pre_d, row.get("modify_date"))
                >= _DISCLOSURE_POSTPONE_DAYS
                and overdue_lo < hi
            ):
                intervals.append((iid, overdue_lo, hi))
    return intervals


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
        lake_query: FactorLakePort,
        reference_store: ReferenceReaderPort,
        catalog_store: FactorCatalogPort,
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
    def catalog_store(self) -> FactorCatalogPort:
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
            raise PanelDatasetNotReadyError(msg)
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

    def _visible_date_spine(
        self,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> EvaluationSpine[pl.DataFrame] | None:
        effective_end = min(end_date, clock.as_of_date)
        if start_date > effective_end:
            return None
        days = self._reference_store.list_trading_days(start_date, effective_end)
        visible_days = [d for d in days if QueryClock.post_close(d) <= clock]
        if not visible_days:
            return None
        return EvaluationSpine(
            frame=pl.DataFrame(
                {"trade_date": visible_days}, schema={"trade_date": pl.Date}
            ),
            decision_phase=ClockPhase.POST_CLOSE,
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
        spine = self._visible_date_spine(
            clock=clock, start_date=start_date, end_date=end_date
        )
        if spine is None:
            return pl.DataFrame(
                schema={"trade_date": pl.Date, "market_return": pl.Float64}
            )
        idx_df = self._lake.query_aligned(
            "idx_bars_daily",
            spine=spine,
            clock=clock,
            columns=("close",),
            partition_filter={"index_code": benchmark_code},
        )
        sub = idx_df.filter(pl.col("close").is_not_null()).sort("trade_date")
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
        spine = self._visible_date_spine(
            clock=clock, start_date=start_date, end_date=end_date
        )
        if spine is None:
            return {}
        idx_df = self._lake.query_aligned(
            "idx_bars_daily",
            spine=spine,
            clock=clock,
            columns=("close",),
            partition_filter={"index_code": benchmark_code},
        )
        if idx_df.is_empty() or "close" not in idx_df.columns:
            return {}
        sub = (
            idx_df.filter(pl.col("close").is_not_null())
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

        spine = self._visible_date_spine(
            clock=clock, start_date=start_date, end_date=effective_end
        )
        if spine is not None:
            idx_df = self._lake.query_aligned(
                "idx_bars_daily",
                spine=spine,
                clock=clock,
                columns=("open", "close"),
                partition_filter={"index_code": benchmark_code},
            )
            sub = idx_df.filter(pl.col("close").is_not_null()).sort("trade_date")
            if not sub.is_empty():
                return _build_ret_frame(sub, "close", "open")
        etf_df = self._lake.query_bar_spine(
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
        etf = self._lake.query_bar_spine(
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
        eq = self._lake.query_bar_spine(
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

    @staticmethod
    def _panel_spine(panel: pl.DataFrame) -> EvaluationSpine[pl.DataFrame]:
        return EvaluationSpine(
            frame=panel.select("instrument_id", "trade_date"),
            decision_phase=ClockPhase.POST_CLOSE,
        )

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
        _ = (start_date, end_date, instrument_ids)
        basic_cols: list[str]
        if deps:
            needed = ["float_market_cap"]
            for dep in sorted(deps):
                if dep.startswith("eq."):
                    raw_col = dep.removeprefix("eq.")
                    if (
                        raw_col in _EQUITY_DAILY_BASIC_VALUE_COLS
                        and raw_col not in needed
                    ):
                        needed.append(raw_col)
            basic_cols = needed
        else:
            basic_cols = sorted(_EQUITY_DAILY_BASIC_VALUE_COLS)

        basic = self._lake.query_aligned(
            "eq_valuation_daily",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=basic_cols,
        )
        value_cols = [
            c
            for c in basic.columns
            if c not in {"instrument_id", "trade_date", "ticker"}
        ]
        if not value_cols:
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("float_market_cap"),
                pl.lit(None, dtype=pl.Float64).alias("eq.float_market_cap"),
                pl.lit(None, dtype=pl.Float64).alias("eq.log_float_market_cap"),
            )
        fmc_series = basic.get_column("float_market_cap").cast(pl.Float64, strict=False)
        attached = panel.with_columns(
            fmc_series.alias("float_market_cap"),
            *(basic.get_column(c).alias(f"eq.{c}") for c in value_cols),
        )
        return attached.with_columns(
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
        _ = instrument_ids
        ind = self._lake.query_aligned(
            "ref_industry_membership_intervals",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=("l1_name", "industry_name"),
        )
        l1_expr = (
            pl.coalesce(["l1_name", "industry_name"])
            if "l1_name" in ind.columns and "industry_name" in ind.columns
            else (
                pl.col("l1_name")
                if "l1_name" in ind.columns
                else (
                    pl.col("industry_name")
                    if "industry_name" in ind.columns
                    else pl.lit(None, dtype=pl.String)
                )
            )
        )
        ind_series = ind.select(
            l1_expr.fill_null("未分类").alias("industry")
        ).get_column("industry")
        return panel.with_columns(
            ind_series.alias("industry"),
            ind_series.alias("eq.industry"),
        )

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
        _ = (start_date, end_date, instrument_ids)
        mf_cols = (
            sorted(dep.removeprefix("eq.") for dep in set(deps) & _MONEYFLOW_DEPS)
            if deps
            else sorted(dep.removeprefix("eq.") for dep in _MONEYFLOW_DEPS)
        )
        mf = self._lake.query_aligned(
            "eq_moneyflow_daily",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=mf_cols,
        )
        return panel.with_columns(
            *(
                mf.get_column(c).alias(f"eq.{c}")
                if c in mf.columns
                else pl.lit(None, dtype=pl.Float64).alias(f"eq.{c}")
                for c in mf_cols
            )
        )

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
        _ = (start_date, end_date, instrument_ids)
        cyq_cols = (
            sorted(dep.removeprefix("eq.") for dep in set(deps) & _CYQ_DEPS)
            if deps
            else sorted(dep.removeprefix("eq.") for dep in _CYQ_DEPS)
        )
        cyq = self._lake.query_aligned(
            "eq_chip_dist_daily",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=cyq_cols,
        )
        return panel.with_columns(
            *(
                cyq.get_column(c).alias(f"eq.{c}")
                if c in cyq.columns
                else pl.lit(None, dtype=pl.Float64).alias(f"eq.{c}")
                for c in cyq_cols
            )
        )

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
        _ = (start_date, end_date, instrument_ids)
        margin_cols = (
            sorted(dep.removeprefix("eq.") for dep in set(deps) & _MARGIN_DEPS)
            if deps
            else sorted(dep.removeprefix("eq.") for dep in _MARGIN_DEPS)
        )
        aligned = self._lake.query_aligned(
            "eq_margin_daily",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=margin_cols,
        )
        out = panel.with_columns(
            *(
                aligned.get_column(c).alias(f"eq.{c}")
                if c in aligned.columns
                else pl.lit(
                    None,
                    dtype=pl.Boolean if c == "is_margin_eligible" else pl.Float64,
                ).alias(f"eq.{c}")
                for c in margin_cols
            )
        )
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
        _ = (start_date, end_date, instrument_ids)
        aligned = self._lake.query_aligned(
            "corp_equity_pledge_weekly",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=("pledge_ratio",),
        )
        if "pledge_ratio" not in aligned.columns:
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.pledge_ratio")
            )
        return panel.with_columns(
            aligned.get_column("pledge_ratio")
            .cast(pl.Float64, strict=False)
            .alias("eq.pledge_ratio")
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
        eq_market = self._lake.query_bar_spine(
            "eq_bars_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            columns=("instrument_id", "trade_date", "amount"),
        )
        if eq_market.is_empty():
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.industry_net_amount")
            )
        market_spine = EvaluationSpine(
            frame=eq_market.select("instrument_id", "trade_date"),
            decision_phase=ClockPhase.POST_CLOSE,
        )
        mf_cols = (
            "net_amount",
            "buy_elg_amount",
            "sell_elg_amount",
            "buy_lg_amount",
            "sell_lg_amount",
            "buy_md_amount",
            "sell_md_amount",
            "buy_sm_amount",
            "sell_sm_amount",
        )
        mf = self._lake.query_aligned(
            "eq_moneyflow_daily",
            spine=market_spine,
            clock=clock,
            columns=mf_cols,
        )
        ind = self._lake.query_aligned(
            "ref_industry_membership_intervals",
            spine=market_spine,
            clock=clock,
            columns=("l1_name", "industry_name"),
        )
        l1_expr = (
            pl.coalesce(["l1_name", "industry_name"])
            if "l1_name" in ind.columns and "industry_name" in ind.columns
            else pl.col("industry_name")
        )
        sw_names = ind.select(l1_expr.alias("_sw_ind_name")).get_column("_sw_ind_name")
        mf_with_ind = (
            eq_market.select(
                "instrument_id",
                "trade_date",
                pl.col("amount").cast(pl.Float64, strict=False).alias("_eq_amount"),
            )
            .with_columns(
                sw_names,
                *(mf.get_column(c) for c in mf_cols if c in mf.columns),
            )
            .filter(
                pl.col("_sw_ind_name").is_not_null()
                & pl.col("net_amount").is_not_null()
            )
        )
        if mf_with_ind.is_empty():
            return panel.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("eq.industry_net_amount")
            )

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
        _ = instrument_ids
        requested_cols = sorted(
            dep.removeprefix("fin.") for dep in deps if dep.startswith("fin.")
        )
        if not requested_cols:
            return panel
        aligned = self._lake.query_aligned(
            "fin_metrics_ttm",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=requested_cols,
            vintage_spec=VintageAlignSpec(
                fiscal_lags=(0,),
                prevent_period_regression=True,
                dual_ttm_anchor=True,
            ),
        )
        return panel.with_columns(
            *(
                aligned.get_column(col).alias(f"fin.{col}")
                if col in aligned.columns
                else pl.lit(None, dtype=pl.Float64).alias(f"fin.{col}")
                for col in requested_cols
            )
        )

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
        raise PanelDatasetNotReadyError(msg)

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
            out = self._join_event_window_flag(
                out,
                dataset_key="corp_share_unlock_events",
                flag_col="has_recent_unlock_30d",
                event_window=EventWindowSpec(
                    anchor_col="unlock_date",
                    offset_start=-15,
                    offset_end=30,
                    aggs=(("*", "any", "has_recent_unlock_30d"),),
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
            out = self._join_event_window_flag(
                out,
                dataset_key="fin_earnings_events",
                flag_col="has_recent_earnings_loss_30d",
                event_window=EventWindowSpec(
                    anchor_col="available_date",
                    offset_start=-30,
                    offset_end=0,
                    filter_expr=(
                        (pl.col("net_profit_min") < 0)
                        | (pl.col("net_profit_yoy_min") < _EARNINGS_SEVERE_DROP_RATE)
                        | (pl.col("net_profit_parent") < 0)
                    ).fill_null(False),
                    aggs=(("*", "any", "has_recent_earnings_loss_30d"),),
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

    def _join_event_window_flag(
        self,
        panel: pl.DataFrame,
        *,
        dataset_key: str,
        flag_col: str,
        event_window: EventWindowSpec[pl.Expr],
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        probe = self._lake.query_active_events(
            dataset_key,
            clock=clock,
            instrument_ids=instrument_ids,
            columns=("available_date",),
        )
        if not self._check_minefield_dataset_ready(
            dataset_key,
            events=probe,
            degraded_datasets_out=degraded_datasets_out,
        ):
            return panel
        aligned = self._lake.query_aligned(
            dataset_key,
            spine=self._panel_spine(panel),
            clock=clock,
            event_window=event_window,
        )
        return panel.with_columns(
            aligned.get_column(flag_col)
            .fill_null(False)
            .cast(pl.Boolean)
            .alias(flag_col)
        )

    def _join_non_standard_audit_flag(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
        degraded_datasets_out: list[str] | None = None,
    ) -> pl.DataFrame:
        events = self._lake.query_active_events(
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
                & pl.col("available_date").is_not_null()
                & pl.col("audit_result").is_not_null()
            )
            .sort(["instrument_id", "available_date", "period_end_date"])
            .unique(subset=["instrument_id", "available_date"], keep="last")
            .select(
                "instrument_id",
                pl.col("available_date").alias("_audit_avail"),
                pl.col("audit_result")
                .cast(pl.String)
                .str.strip_chars()
                .alias("_audit_result"),
            )
            .sort(["instrument_id", "_audit_avail"])
        )
        if audits.is_empty():
            return panel.with_columns(pl.lit(False).alias("has_non_standard_audit"))
        joined = panel.sort(["instrument_id", "trade_date"]).join_asof(
            audits,
            left_on="trade_date",
            right_on="_audit_avail",
            by="instrument_id",
            strategy="backward",
        )
        is_non_std = (
            pl.col("_audit_result").is_not_null()
            & (pl.col("_audit_result") != "")
            & (pl.col("_audit_result") != _STANDARD_AUDIT_OPINION)
        )
        return joined.with_columns(is_non_std.alias("has_non_standard_audit")).drop(
            ["_audit_avail", "_audit_result"]
        )

    def _attach_delayed_disclosure_flag(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None,
    ) -> pl.DataFrame:
        events = self._lake.query_active_events(
            "fin_earnings_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
        discs = (
            events.filter(
                (pl.col("event_type") == "disclosure")
                & ~pl.col("is_cancelled").fill_null(False)
                & pl.col("available_date").is_not_null()
                & pl.col("pre_date").is_not_null()
            )
            if not events.is_empty() and "pre_date" in events.columns
            else pl.DataFrame()
        )
        if discs.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("delayed_disclosure_flag"),
                pl.lit(False).alias("eq.delayed_disclosure_flag"),
            )

        intervals = _build_delayed_disclosure_intervals(discs)
        out = _interval_any_on_panel(
            panel, intervals, flag_col="delayed_disclosure_flag"
        )
        return out.with_columns(
            pl.col("delayed_disclosure_flag").alias("eq.delayed_disclosure_flag")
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
        events = self._lake.query_active_events(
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
        dir_upper = (
            pl.col("trade_direction")
            .cast(pl.String)
            .str.strip_chars()
            .str.to_uppercase()
        )
        is_reduction = dir_upper.is_in(["DECREASE", "DE", "SELL"]) | pl.col(
            "trade_direction"
        ).cast(pl.String).str.contains("减")
        reductions = events.filter(
            ~pl.col("is_cancelled").fill_null(False)
            & pl.col("available_date").is_not_null()
            & is_reduction.fill_null(False)
            & pl.col("trade_stage").is_in(["plan", "actual"])
        )
        if reductions.is_empty():
            return panel.with_columns(
                pl.lit(False).alias("has_recent_holder_reduce_30d")
            )

        intervals = _build_holder_reduction_intervals(
            reductions, window_days=window_days
        )
        return _interval_any_on_panel(
            panel, intervals, flag_col="has_recent_holder_reduce_30d"
        )

    def _attach_macro_columns(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        deps: Collection[str],
    ) -> pl.DataFrame:
        _ = (start_date, end_date)
        macro_frame = panel.select("trade_date").unique().sort("trade_date")
        macro_spine = EvaluationSpine(
            frame=macro_frame, decision_phase=ClockPhase.POST_CLOSE
        )
        if "macro.cn_10y" in deps or "macro.csi300_erp" in deps:
            macro_frame = self._join_cn_10y(macro_frame, macro_spine, clock)
        if "macro.us_10y" in deps:
            macro_frame = self._join_us_10y(macro_frame, macro_spine, clock)
        if "macro.csi300_erp" in deps:
            macro_frame = self._join_csi300_erp(macro_frame, macro_spine, clock)
        for dep, product in (
            ("macro.im_basis_ann", "IM"),
            ("macro.ic_basis_ann", "IC"),
        ):
            if dep in deps:
                macro_frame = self._join_futures_basis(
                    macro_frame, macro_spine, dep, product, clock
                )
        return panel.join(macro_frame, on="trade_date", how="left")

    def _join_cn_10y(
        self,
        macro_frame: pl.DataFrame,
        macro_spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
    ) -> pl.DataFrame:
        for code in _CN_10Y_CODES:
            aligned = self._lake.query_aligned(
                "macro_cn_indicators_pit",
                spine=macro_spine,
                clock=clock,
                columns=("value",),
                partition_filter={"indicator_code": code},
            )
            if (
                "value" in aligned.columns
                and aligned.get_column("value").null_count() < aligned.height
            ):
                val = pl.col("value").cast(pl.Float64, strict=False)
                series = aligned.select(
                    pl.when(val.abs() > 1.0)
                    .then(val / 100.0)
                    .otherwise(val)
                    .alias("macro.cn_10y")
                ).get_column("macro.cn_10y")
                return macro_frame.with_columns(series)
        return macro_frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("macro.cn_10y")
        )

    def _join_us_10y(
        self,
        macro_frame: pl.DataFrame,
        macro_spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
    ) -> pl.DataFrame:
        for col_name, code in _US_10Y_SERIES_FILTERS:
            aligned = self._lake.query_aligned(
                "macro_us_indicators_pit",
                spine=macro_spine,
                clock=clock,
                columns=("value",),
                partition_filter={col_name: code},
            )
            if (
                "value" in aligned.columns
                and aligned.get_column("value").null_count() < aligned.height
            ):
                val = pl.col("value").cast(pl.Float64, strict=False)
                series = aligned.select(
                    pl.when(val.abs() > _YIELD_DECIMAL_THRESHOLD)
                    .then(val / 100.0)
                    .otherwise(val)
                    .alias("macro.us_10y")
                ).get_column("macro.us_10y")
                return macro_frame.with_columns(series)
        return macro_frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("macro.us_10y")
        )

    def _join_csi300_erp(
        self,
        macro_frame: pl.DataFrame,
        macro_spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
    ) -> pl.DataFrame:
        aligned = self._lake.query_aligned(
            "idx_valuation_daily",
            spine=macro_spine,
            clock=clock,
            columns=("pe_ttm",),
            partition_filter={"index_code": "000300.SH"},
        )
        if (
            "pe_ttm" not in aligned.columns
            or aligned.get_column("pe_ttm").null_count() == aligned.height
        ):
            return macro_frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("macro.csi300_erp")
            )
        pe = aligned.get_column("pe_ttm").cast(pl.Float64, strict=False)
        return (
            macro_frame.with_columns(pe.alias("_pe_ttm"))
            .with_columns(
                pl.when(pl.col("_pe_ttm") > 0)
                .then(1.0 / pl.col("_pe_ttm") - pl.col("macro.cn_10y"))
                .otherwise(None)
                .alias("macro.csi300_erp")
            )
            .drop("_pe_ttm")
        )

    def _join_futures_basis(
        self,
        macro_frame: pl.DataFrame,
        macro_spine: EvaluationSpine[pl.DataFrame],
        dep: str,
        product: str,
        clock: QueryClock,
    ) -> pl.DataFrame:
        aligned = self._lake.query_aligned(
            "fut_index_basis_daily",
            spine=macro_spine,
            clock=clock,
            columns=("annualized_basis_rate",),
            partition_filter={"product": product},
        )
        if "annualized_basis_rate" not in aligned.columns:
            return macro_frame.with_columns(pl.lit(None, dtype=pl.Float64).alias(dep))
        return macro_frame.with_columns(
            aligned.get_column("annualized_basis_rate")
            .cast(pl.Float64, strict=False)
            .alias(dep)
        )
