"""Cross-table in-memory Polars panel builder strictly bounded by QueryClock."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Final, Literal

import polars as pl
from ditto_kernel.etf_taxonomy import evaluate_etf_master_eligibility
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
from ditto_features.panel._cb_panel import build_cb_base_panel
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
    "PanelAssetClass",
    "PanelBuildRequest",
    "panel_history_start",
    "panel_reference_inputs",
]

type AssetClass = Literal["stock", "etf"]
type PanelAssetClass = Literal["stock", "etf", "cb"]

_EQUITY_BASE_QUERY_COLUMNS: tuple[str, ...] = (
    "instrument_id",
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
    "is_suspended",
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
    "CN10Y",
    "CN_BOND_YIELD_10Y",
    "cn_10y",
    "cn_bond_10y",
    "cn_bond_yield_10y",
    "cgb_10y",
)
_US_10Y_CODES: Final[tuple[str, ...]] = (
    "US10Y",
    "DGS10",
    "GS10",
    "US_BOND_YIELD_10Y",
    "us_10y",
)
_STOCK_LIMIT_EPS: Final[float] = 1e-4
_ETF_LIMIT_EPS: Final[float] = 5e-4
_MM_CLOSE_THRESHOLD: Final[float] = 50.0
_MM_NAV_THRESHOLD: Final[float] = 2.0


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
    asset_class: PanelAssetClass = "stock"
    dependencies: tuple[str, ...] = ()
    lookback_days: int = 0
    instrument_ids: tuple[int, ...] | None = None
    mask_config: TradableMaskConfig | None = None
    include_quarantined: bool = False
    degraded_datasets_out: list[str] | None = None


def panel_history_start(
    start: date, lookback_days: int, asset_class: PanelAssetClass
) -> date:
    lookback = max(lookback_days, 30) if asset_class == "cb" else lookback_days
    padding = max(30, int(lookback * 1.8) + 40)
    return date.fromordinal(max(1, start.toordinal() - padding))


def _resolve_benchmark_instrument_id(
    reference: ReferenceReaderPort, code: str
) -> int | None:
    resolved = reference.resolve_instrument_id(code)
    if resolved is not None:
        return int(resolved)
    for row in reference.list_instruments(search=code, limit=5):
        if code in {row.vendor_code, row.ticker}:
            return int(row.instrument_id)
    return None


def _sector_name_lookup(reference: ReferenceReaderPort) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for tax in ("sw_2014", "sw_2021", "sw_pit"):
        for row in reference.list_taxonomy_sectors(taxonomy=tax):
            mapping[row.sector_code] = row.sector_name
    return mapping


_FUTURES_BASIS_PRODUCTS = (("macro.im_basis_ann", "IM"), ("macro.ic_basis_ann", "IC"))


def _resolve_futures_id(reference: ReferenceReaderPort, product: str) -> int | None:
    row = reference.get_futures_product(product)
    return (
        row.instrument_id
        if row is not None
        else reference.resolve_instrument_id(product)
    )


def panel_reference_inputs(
    reference: ReferenceReaderPort,
    *,
    asset_class: PanelAssetClass,
    dependencies: Sequence[str],
) -> dict[str, object]:
    """Resolve the reference mappings used independently of the lake generation."""
    deps = frozenset(map(normalize_dsl_column_name, dependencies))
    inputs: dict[str, object] = {
        "benchmark": _resolve_benchmark_instrument_id(reference, "000300.SH")
    }
    if asset_class == "stock":
        inputs["sectors"] = _sector_name_lookup(reference)
    if {"macro.cn_10y", "macro.csi300_erp"}.intersection(deps):
        inputs["cn_yields"] = [
            reference.resolve_instrument_id(code) for code in _CN_10Y_CODES
        ]
    if "macro.us_10y" in deps:
        inputs["us_yields"] = [
            reference.resolve_instrument_id(code) for code in _US_10Y_CODES
        ]
    for dep, product in _FUTURES_BASIS_PRODUCTS:
        if dep in deps:
            inputs[dep] = _resolve_futures_id(reference, product)
    return inputs


class FactorPanelBuilder:
    """Assemble zero-materialization cross-table Polars panels from Lake v2."""

    def __init__(
        self,
        *,
        lake_query: FactorLakePort,
        reference_store: ReferenceReaderPort,
        catalog_store: FactorCatalogPort,
        external_signal_store: ExternalAlphaSignalStorePort | None = None,
        external_signal_allowed_dirs: Sequence[Path | str] | None = None,
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._external_signal_store = external_signal_store
        self._external_signal_allowed_dirs = (
            tuple(external_signal_allowed_dirs)
            if external_signal_allowed_dirs is not None
            else None
        )

    @property
    def aligned_lake_reader(self) -> FactorLakePort:
        """Return the narrow ``AlignedLakeReader`` port bound to this builder."""
        return self._lake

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
        padded_start = panel_history_start(
            request.start_date, request.lookback_days, request.asset_class
        )
        if request.asset_class == "etf":
            panel = self._build_etf_base(request, padded_start, effective_end)
        elif request.asset_class == "cb":
            panel = build_cb_base_panel(
                lake=self._lake,
                reference_store=self._reference_store,
                clock=request.clock,
                start_date=padded_start,
                end_date=effective_end,
                instrument_ids=request.instrument_ids,
            )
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

    def _signal_registry(self) -> ExternalSignalRegistryService:
        if self._external_signal_store is None:
            msg = "external_signal_store is required to resolve ext.* dependencies"
            raise PanelDatasetNotReadyError(msg)
        return ExternalSignalRegistryService(
            self._external_signal_store,
            allowed_dirs=self._external_signal_allowed_dirs,
        )

    def external_signal_revisions(
        self, dependencies: Sequence[str]
    ) -> dict[str, tuple[int, ...]]:
        """Capture only local files used by the specified panel."""
        names = [
            dep.removeprefix("ext.") for dep in dependencies if dep.startswith("ext.")
        ]
        if not names:
            return {}
        registry = self._signal_registry()
        return {name: registry.file_revision(name) for name in names}

    def _attach_external_signal_columns(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        ext_deps: Sequence[str],
    ) -> pl.DataFrame:
        registry = self._signal_registry()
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
            reference_store=self._reference_store,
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
        bench_iid = _resolve_benchmark_instrument_id(
            self._reference_store, benchmark_code
        )
        if spine is None or bench_iid is None:
            return pl.DataFrame(
                schema={"trade_date": pl.Date, "market_return": pl.Float64}
            )
        idx_df = self._lake.query_aligned(
            "idx_bar_daily",
            spine=spine,
            clock=clock,
            columns=("close",),
            partition_filter={"instrument_id": str(bench_iid)},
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
        bench_iid = _resolve_benchmark_instrument_id(
            self._reference_store, benchmark_code
        )
        if spine is None or bench_iid is None:
            return {}
        idx_df = self._lake.query_aligned(
            "idx_bar_daily",
            spine=spine,
            clock=clock,
            columns=("close",),
            partition_filter={"instrument_id": str(bench_iid)},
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

        bench_iid = _resolve_benchmark_instrument_id(
            self._reference_store, benchmark_code
        )
        spine = self._visible_date_spine(
            clock=clock, start_date=start_date, end_date=effective_end
        )
        if spine is not None and bench_iid is not None:
            idx_df = self._lake.query_aligned(
                "idx_bar_daily",
                spine=spine,
                clock=clock,
                columns=("open", "close"),
                partition_filter={"instrument_id": str(bench_iid)},
            )
            sub = idx_df.filter(pl.col("close").is_not_null()).sort("trade_date")
            if not sub.is_empty():
                return _build_ret_frame(sub, "close", "open")
        if bench_iid is not None:
            etf_df = self._lake.query_bar_spine(
                "etf_bar_daily",
                clock=clock,
                start_date=start_date,
                end_date=effective_end,
                instrument_ids=(bench_iid,),
            )
            if not etf_df.is_empty():
                sub = etf_df.sort("trade_date")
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

    def _attach_etf_static_profile(self, etf: pl.DataFrame) -> pl.DataFrame:
        profiles = self._reference_store.list_etf_profiles()
        instruments = self._reference_store.list_instruments(asset_class="etf")
        rows_by_id: dict[int, tuple[str, float, int]] = {}
        for inst in instruments:
            rows_by_id[inst.instrument_id] = (
                inst.etf_category or "ETF",
                float(inst.price_limit_rate)
                if inst.price_limit_rate is not None
                else 0.10,
                int(inst.nav_lag_days) if inst.nav_lag_days is not None else 0,
            )
        for iid, prof in profiles.items():
            rows_by_id[iid] = (
                prof.etf_category or "ETF",
                float(prof.price_limit_rate),
                int(prof.nav_lag_days),
            )
        if not rows_by_id:
            return etf.with_columns(
                pl.lit("ETF", dtype=pl.String).alias("etf_category"),
                pl.lit(0.10, dtype=pl.Float64).alias("price_limit_rate"),
                pl.lit(0, dtype=pl.Int64).alias("_nav_lag_days"),
            )
        prof_df = pl.DataFrame(
            [
                {
                    "instrument_id": iid,
                    "etf_category": cat,
                    "price_limit_rate": limit_rate,
                    "_nav_lag_days": lag,
                }
                for iid, (cat, limit_rate, lag) in rows_by_id.items()
            ],
            schema={
                "instrument_id": pl.Int64,
                "etf_category": pl.String,
                "price_limit_rate": pl.Float64,
                "_nav_lag_days": pl.Int64,
            },
        )
        drop_overlap = [
            c
            for c in ("etf_category", "price_limit_rate", "_nav_lag_days")
            if c in etf.columns
        ]
        base = etf.drop(drop_overlap) if drop_overlap else etf
        return base.join(prof_df, on="instrument_id", how="left").with_columns(
            pl.col("etf_category").fill_null("ETF"),
            pl.col("price_limit_rate").fill_null(0.10),
            pl.col("_nav_lag_days").fill_null(0),
        )

    def _build_etf_base(
        self,
        request: PanelBuildRequest,
        padded_start: date,
        effective_end: date,
    ) -> pl.DataFrame:
        etf = self._lake.query_bar_spine(
            "etf_bar_daily",
            clock=request.clock,
            start_date=padded_start,
            end_date=effective_end,
            instrument_ids=request.instrument_ids,
            include_quarantined=request.include_quarantined,
        )
        if etf.is_empty():
            return etf
        etf = self._attach_etf_static_profile(etf.sort(["instrument_id", "trade_date"]))
        instruments = self._reference_store.list_instruments(asset_class="etf")
        eligible_ids: list[int] = []
        lifecycle_by_id: dict[int, tuple[date | None, date | None]] = {}
        for inst in instruments:
            verdict = evaluate_etf_master_eligibility(
                ticker=inst.vendor_code,
                name=inst.name,
                asset_class=inst.asset_class,
                exchange=inst.exchange,
                etf_category=inst.etf_category,
                list_date=inst.list_date,
                delist_date=inst.delist_date,
            )
            if verdict.eligible:
                eligible_ids.append(inst.instrument_id)
                lifecycle_by_id[inst.instrument_id] = (inst.list_date, inst.delist_date)
        if not eligible_ids:
            return etf.head(0)
        etf = etf.filter(pl.col("instrument_id").is_in(eligible_ids))
        if not etf.is_empty():
            life_df = pl.DataFrame(
                [
                    {"instrument_id": iid, "_elig_list_d": ld, "_elig_delist_d": dd}
                    for iid, (ld, dd) in lifecycle_by_id.items()
                ],
                schema={
                    "instrument_id": pl.Int64,
                    "_elig_list_d": pl.Date,
                    "_elig_delist_d": pl.Date,
                },
            )
            etf = (
                etf.join(life_df, on="instrument_id", how="inner")
                .filter(
                    pl.col("_elig_list_d").is_not_null()
                    & (pl.col("trade_date") >= pl.col("_elig_list_d"))
                    & (
                        pl.col("_elig_delist_d").is_null()
                        | (pl.col("trade_date") < pl.col("_elig_delist_d"))
                    )
                )
                .drop(["_elig_list_d", "_elig_delist_d"])
            )
        if etf.is_empty():
            return etf
        nav_aligned = self._lake.query_aligned(
            "etf_nav_daily",
            spine=self._panel_spine(etf),
            clock=request.clock,
            columns=("unit_nav", "accum_nav", "fund_shares"),
        )
        unit_nav_s = (
            nav_aligned.get_column("unit_nav").cast(pl.Float64, strict=False)
            if "unit_nav" in nav_aligned.columns
            else pl.Series("unit_nav", [None] * etf.height, dtype=pl.Float64)
        )
        accum_nav_s = (
            nav_aligned.get_column("accum_nav").cast(pl.Float64, strict=False)
            if "accum_nav" in nav_aligned.columns
            else pl.Series("accum_nav", [None] * etf.height, dtype=pl.Float64)
        )
        fund_shares_s = (
            nav_aligned.get_column("fund_shares").cast(pl.Float64, strict=False)
            if "fund_shares" in nav_aligned.columns
            else pl.Series("fund_shares", [None] * etf.height, dtype=pl.Float64)
        )
        etf = etf.with_columns(
            unit_nav_s.alias("_unit_nav"),
            accum_nav_s.alias("_accum_nav"),
            fund_shares_s.alias("_fund_shares"),
        )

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
        lim_pct = (
            pl.col("price_limit_rate").cast(pl.Float64, strict=False).fill_null(0.10)
        )
        pre_c = (
            pl.col("pre_close").cast(pl.Float64, strict=False)
            if "pre_close" in etf.columns
            else pl.lit(None, dtype=pl.Float64)
        )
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
        etf_at_up = (
            etf_lim_up.is_not_null() & (pl.col("close") >= etf_lim_up - _ETF_LIMIT_EPS)
        ).fill_null(False)
        etf_at_dn = (
            etf_lim_dn.is_not_null() & (pl.col("close") <= etf_lim_dn + _ETF_LIMIT_EPS)
        ).fill_null(False)
        etf_one_word = (
            (pl.col("high") > 0)
            & ((pl.col("high") - pl.col("low")).abs() <= _PRICE_EQ_TOL)
            & (etf_at_up | etf_at_dn)
        ).fill_null(False)
        etf_open_at_up = (
            etf_lim_up.is_not_null() & (pl.col("open") >= etf_lim_up - _ETF_LIMIT_EPS)
        ).fill_null(False)

        # Look-ahead-free dynamic synthesis from causal etf_nav_daily alignment.
        close_col = pl.col("close").cast(pl.Float64, strict=False)
        nav_col = pl.col("_unit_nav")
        is_mm_quote = (
            (pl.col("etf_category").str.to_lowercase() == "money")
            & (close_col >= _MM_CLOSE_THRESHOLD)
            & (nav_col <= _MM_NAV_THRESHOLD)
        )
        raw_prem = (
            pl.when(nav_col.is_not_null() & (nav_col > 0.0) & close_col.is_not_null())
            .then(
                pl.when(is_mm_quote)
                .then((close_col - 100.0) / 100.0)
                .otherwise((close_col - nav_col) / nav_col)
            )
            .otherwise(None)
        )
        nav_prem_expr = (
            pl.when(pl.col("_nav_lag_days") == 0)
            .then(raw_prem)
            .otherwise(None)
            .cast(pl.Float64)
        )
        lagged_prem_expr = (
            pl.when(pl.col("_nav_lag_days") > 0)
            .then(raw_prem)
            .otherwise(None)
            .cast(pl.Float64)
        )
        prev_shares = pl.col("_fund_shares").shift(1).over("instrument_id")
        share_change_expr = (
            pl.when(pl.col("_fund_shares").is_not_null() & prev_shares.is_not_null())
            .then(pl.col("_fund_shares") - prev_shares)
            .otherwise(None)
            .cast(pl.Float64)
        )
        est_flow_expr = (
            pl.when(
                share_change_expr.is_not_null()
                & nav_col.is_not_null()
                & (nav_col > 0.0)
            )
            .then(share_change_expr * nav_col)
            .otherwise(None)
            .cast(pl.Float64)
        )

        prev_adj_close = adj_close.forward_fill().shift(1).over("instrument_id")
        adj_ret = adj_close / prev_adj_close - 1.0
        panel = (
            etf.with_columns(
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
                nav_prem_expr.alias("etf.nav_premium_rate"),
                lagged_prem_expr.alias("etf.lagged_premium_rate"),
                pl.col("_fund_shares").alias("etf.fund_shares"),
                share_change_expr.alias("etf.share_change_1d"),
                est_flow_expr.alias("etf.est_net_flow_cny"),
                nav_col.alias("etf.unit_nav"),
                nav_col.alias("unit_nav"),
                pl.col("_accum_nav").alias("accum_nav"),
                pl.col("_fund_shares").alias("fund_shares"),
                adj_open.alias("market.open"),
                adj_high.alias("market.high"),
                adj_low.alias("market.low"),
                adj_close.alias("market.close"),
                pl.col("volume").alias("market.volume"),
                pl.col("amount").alias("market.amount"),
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
            )
            .with_columns(pl.col("adv_20d").alias("etf.adv_20d"))
            .drop(["_unit_nav", "_accum_nav", "_fund_shares", "_nav_lag_days"])
        )
        return self._attach_instrument_metadata(panel)

    def _build_equity_base(
        self,
        request: PanelBuildRequest,
        padded_start: date,
        effective_end: date,
    ) -> pl.DataFrame:
        eq = self._lake.query_bar_spine(
            "eq_bar_daily",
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
        stock_lim_up = (
            pl.col("up_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") >= pl.col("up_limit") - _STOCK_LIMIT_EPS)
        ).fill_null(False)
        stock_lim_down = (
            pl.col("down_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") <= pl.col("down_limit") + _STOCK_LIMIT_EPS)
        ).fill_null(False)
        stock_one_word = (
            (stock_lim_up | stock_lim_down)
            & pl.col("high").is_not_null()
            & pl.col("low").is_not_null()
            & ((pl.col("high") - pl.col("low")).abs() < _STOCK_LIMIT_EPS)
        ).fill_null(False)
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
            stock_lim_up.alias("is_limit_up"),
            stock_lim_down.alias("is_limit_down"),
            stock_one_word.alias("is_one_word_limit"),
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
        panel = self._attach_security_status(panel, clock=request.clock)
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

    def _attach_security_status(
        self,
        panel: pl.DataFrame,
        *,
        clock: QueryClock,
    ) -> pl.DataFrame:
        aligned = self._lake.query_aligned(
            "ref_security_status_intervals",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=("is_st",),
        )
        if "is_st" not in aligned.columns:
            return panel.with_columns(pl.lit(False, dtype=pl.Boolean).alias("is_st"))
        return panel.with_columns(
            aligned.get_column("is_st")
            .cast(pl.Boolean, strict=False)
            .fill_null(False)
            .alias("is_st")
        )

    def _attach_instrument_metadata(self, panel: pl.DataFrame) -> pl.DataFrame:
        instruments = self._reference_store.list_instruments()
        if not instruments:
            fallback_ticker = (
                pl.col("ticker")
                if "ticker" in panel.columns
                else (
                    pl.col("ts_code")
                    if "ts_code" in panel.columns
                    else pl.col("instrument_id").cast(pl.String)
                )
            )
            extras = [
                fallback_ticker.alias("ticker"),
                fallback_ticker.alias("name"),
                pl.lit(None, dtype=pl.Int64).alias("days_since_list"),
            ]
            if "board" not in panel.columns:
                extras.append(pl.lit("main", dtype=pl.String).alias("board"))
            return panel.with_columns(extras)
        meta_rows = [
            {
                "instrument_id": inst.instrument_id,
                "_ref_ticker": inst.vendor_code,
                "_ref_name": inst.name or inst.vendor_code,
                "_ref_board": inst.board or "main",
                "_ref_list_date": inst.list_date,
            }
            for inst in instruments
        ]
        meta_df = pl.DataFrame(
            meta_rows,
            schema={
                "instrument_id": pl.Int64,
                "_ref_ticker": pl.String,
                "_ref_name": pl.String,
                "_ref_board": pl.String,
                "_ref_list_date": pl.Date,
            },
        )
        joined = panel.join(meta_df, on="instrument_id", how="left")
        ticker_expr = (
            pl.coalesce(pl.col("ticker"), pl.col("_ref_ticker"))
            if "ticker" in panel.columns
            else pl.coalesce(
                pl.col("_ref_ticker"), pl.col("instrument_id").cast(pl.String)
            )
        )
        board_expr = (
            pl.coalesce(pl.col("board"), pl.col("_ref_board"))
            if "board" in panel.columns
            else pl.col("_ref_board").fill_null("main")
        )
        return joined.with_columns(
            ticker_expr.alias("ticker"),
            pl.coalesce(pl.col("_ref_name"), ticker_expr).alias("name"),
            board_expr.alias("board"),
            pl.when(pl.col("_ref_list_date").is_not_null())
            .then((pl.col("trade_date") - pl.col("_ref_list_date")).dt.total_days())
            .otherwise(None)
            .alias("days_since_list"),
        ).drop(["_ref_ticker", "_ref_name", "_ref_board", "_ref_list_date"])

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

    def _map_industry_l1_names(
        self, aligned: pl.DataFrame, *, default_label: str | None
    ) -> pl.Series:
        if "l1_code" not in aligned.columns:
            return pl.Series(
                "industry", [default_label] * aligned.height, dtype=pl.String
            )
        code_map = _sector_name_lookup(self._reference_store)
        l1_expr = pl.col("l1_code").replace(code_map) if code_map else pl.col("l1_code")
        if default_label is not None:
            l1_expr = l1_expr.fill_null(default_label)
        return aligned.select(l1_expr.cast(pl.String).alias("industry")).get_column(
            "industry"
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
            "ref_industry_intervals",
            spine=self._panel_spine(panel),
            clock=clock,
            columns=("l1_code",),
            partition_filter={"taxonomy": "sw_pit"},
        )
        ind_series = self._map_industry_l1_names(ind, default_label="未分类")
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
            "eq_chip_distribution_daily",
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
            sorted(
                dep.removeprefix("eq.")
                for dep in set(deps) & _MARGIN_DEPS
                if dep != "eq.is_margin_eligible"
            )
            if deps
            else sorted(
                dep.removeprefix("eq.")
                for dep in _MARGIN_DEPS
                if dep != "eq.is_margin_eligible"
            )
        )
        out = panel
        if margin_cols:
            aligned = self._lake.query_aligned(
                "eq_margin_daily",
                spine=self._panel_spine(panel),
                clock=clock,
                columns=margin_cols,
            )
            out = out.with_columns(
                *(
                    aligned.get_column(c).alias(f"eq.{c}")
                    if c in aligned.columns
                    else pl.lit(None, dtype=pl.Float64).alias(f"eq.{c}")
                    for c in margin_cols
                )
            )
        if not deps or "eq.is_margin_eligible" in deps:
            elig = self._lake.query_aligned(
                "ref_margin_eligibility_intervals",
                spine=self._panel_spine(panel),
                clock=clock,
                columns=("is_margin_buy_eligible",),
            )
            elig_series = (
                elig.get_column("is_margin_buy_eligible")
                .cast(pl.Boolean, strict=False)
                .fill_null(False)
                if "is_margin_buy_eligible" in elig.columns
                else pl.Series(
                    "eq.is_margin_eligible", [False] * panel.height, dtype=pl.Boolean
                )
            )
            out = out.with_columns(elig_series.alias("eq.is_margin_eligible"))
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
            "eq_bar_daily",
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
            "ref_industry_intervals",
            spine=market_spine,
            clock=clock,
            columns=("l1_code",),
            partition_filter={"taxonomy": "sw_pit"},
        )
        sw_names = self._map_industry_l1_names(ind, default_label=None).alias(
            "_sw_ind_name"
        )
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
            "fin_metric_vintages",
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
        for dep, product in _FUTURES_BASIS_PRODUCTS:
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
            rate_iid = self._reference_store.resolve_instrument_id(code)
            if rate_iid is None:
                continue
            aligned = self._lake.query_aligned(
                "rate_cn_yield_daily",
                spine=macro_spine,
                clock=clock,
                columns=("yield_rate",),
                partition_filter={"instrument_id": str(rate_iid)},
            )
            if (
                "yield_rate" in aligned.columns
                and aligned.get_column("yield_rate").null_count() < aligned.height
            ):
                val = pl.col("yield_rate").cast(pl.Float64, strict=False)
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
        for code in _US_10Y_CODES:
            rate_iid = self._reference_store.resolve_instrument_id(code)
            if rate_iid is None:
                continue
            aligned = self._lake.query_aligned(
                "rate_us_yield_daily",
                spine=macro_spine,
                clock=clock,
                columns=("yield_rate",),
                partition_filter={"instrument_id": str(rate_iid)},
            )
            if (
                "yield_rate" in aligned.columns
                and aligned.get_column("yield_rate").null_count() < aligned.height
            ):
                val = pl.col("yield_rate").cast(pl.Float64, strict=False)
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
        csi_iid = _resolve_benchmark_instrument_id(self._reference_store, "000300.SH")
        if csi_iid is None:
            return macro_frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("macro.csi300_erp")
            )
        aligned = self._lake.query_aligned(
            "idx_valuation_daily",
            spine=macro_spine,
            clock=clock,
            columns=("pe_ttm",),
            partition_filter={"instrument_id": str(csi_iid)},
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
        fut_iid = _resolve_futures_id(self._reference_store, product)
        if fut_iid is None:
            return macro_frame.with_columns(pl.lit(None, dtype=pl.Float64).alias(dep))
        aligned = self._lake.query_aligned(
            "fut_index_basis_daily",
            spine=macro_spine,
            clock=clock,
            columns=("annualized_basis_rate",),
            partition_filter={"instrument_id": str(fut_iid)},
        )
        if "annualized_basis_rate" not in aligned.columns:
            return macro_frame.with_columns(pl.lit(None, dtype=pl.Float64).alias(dep))
        return macro_frame.with_columns(
            aligned.get_column("annualized_basis_rate")
            .cast(pl.Float64, strict=False)
            .alias(dep)
        )
