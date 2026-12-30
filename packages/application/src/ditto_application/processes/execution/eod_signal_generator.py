"""
Post-Close EOD Signal & Joint-Pool Netting Generator deep module.

Encapsulates 5-block ``StrategyDecisionCore`` evaluation, bound-Paper trailing
stops, defensive asset overlays, multi-strategy joint-cash netting, KillSwitch /
industry concentration gating, and immutable ``EodSignalPackage`` persistence.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import load_industry_map
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import apply_factor_preprocessing
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    apply_tradable_mask,
)
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import logger
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_strategy.macro_regime import MacroRegimeEvaluator, MacroRegimeSnapshot
from ditto_strategy.specs.buffer import apply_buffer_selection, rank_scores
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.screener import (
    apply_filter_rules,
    apply_market_cap_bounds,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.eod_signal_overlays import (
    EquitySignalRowInput,
    apply_defensive_and_vol_target,
    build_equity_signal_item,
    compute_atr20_by_iid,
    compute_target_weights,
    empty_package,
    evaluate_regime_overlay,
    extract_open_entry_dates,
    is_trailing_stop_breached,
    package_id,
    require_signal_reference_price,
    resolve_signal_lookback_and_deps,
    signal_id,
    spec_to_mask_config,
    spec_to_preprocess_config,
)
from ditto_application.processes.execution.portfolio_netting import (
    PortfolioNettingCoordinator,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    SignalPrecheckResult,
    SignalReadinessGate,
    Wave2AutomationStores,
    apply_kill_switch_to_package,
    next_session_date,
)

__all__ = ["EodSignalGenerator"]

_APRIL_MONTH: Final[int] = 4
_EPS: Final[float] = 1e-12


def _load_peak_and_latest_closes(
    lake_query: LakeQueryService,
    *,
    entry_date_by_iid: dict[int, date],
    clock: QueryClock,
) -> tuple[dict[int, float], dict[int, float]]:
    """Load split-adjusted peak and latest closes from Lake v2 for trailing stops."""
    min_entry = min(entry_date_by_iid.values())
    signal_date = clock.as_of_date
    peak_by_iid: dict[int, float] = {}
    latest_by_iid: dict[int, float] = {}
    for ds in ("eq_bar_daily", "etf_bar_daily"):
        try:
            hist_df = lake_query.query(
                ds,
                clock=clock,
                start_date=min_entry,
                end_date=signal_date,
                instrument_ids=sorted(entry_date_by_iid),
            )
        except Exception as exc:
            logger.debug(
                "Skipping close lookup in trailing stop",
                event="wave2_trailing_stop_close_lookup_skipped",
                dataset=ds,
                error=str(exc),
            )
            continue
        if hist_df.is_empty() or "close" not in hist_df.columns:
            continue
        adj_col = "adj_factor"
        if adj_col in hist_df.columns:
            px_expr = (
                pl.when(
                    pl.col(adj_col).cast(pl.Float64, strict=False).is_not_null()
                    & (pl.col(adj_col).cast(pl.Float64, strict=False) > 0.0)
                )
                .then(
                    pl.col("close").cast(pl.Float64, strict=False)
                    * pl.col(adj_col).cast(pl.Float64, strict=False)
                )
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("_adj_px")
            )
        else:
            px_expr = pl.col("close").cast(pl.Float64, strict=False).alias("_adj_px")
        for row in (
            hist_df.select("instrument_id", "trade_date", px_expr)
            .sort("trade_date")
            .iter_rows(named=True)
        ):
            iid = int(row["instrument_id"])
            ed = entry_date_by_iid.get(iid)
            td_raw = row["trade_date"]
            td_d = (
                td_raw if isinstance(td_raw, date) else date.fromisoformat(str(td_raw))
            )
            px = row.get("_adj_px")
            if (
                ed is None
                or td_d < ed
                or not isinstance(px, (int, float))
                or isinstance(px, bool)
                or px <= 0.0
            ):
                continue
            px_f = float(px)
            peak_by_iid[iid] = max(peak_by_iid.get(iid, 0.0), px_f)
            if td_d == signal_date:
                latest_by_iid[iid] = px_f
    return peak_by_iid, latest_by_iid


class EodSignalGenerator:
    """
    Deep module generating PIT-safe EOD signal packages and netted portfolios.

    Primary entrypoints:
    - ``generate_for_date``: emits & persists all Active strategies + netted
      portfolios for ``POST_CLOSE(target_date)`` with KillSwitch gating;
    - ``preview_strategy``: read-only in-memory evaluation with watermark lineage.
    """

    def __init__(
        self,
        *,
        stores: Wave2AutomationStores,
        readiness_gate: SignalReadinessGate,
        panel_builder: FactorPanelBuilder,
        lake_query: LakeQueryService,
        portfolio_netter: PortfolioNettingCoordinator | None = None,
        compiler: ExpressionCompiler | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        resolved_clock_fn = (
            clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        )
        self._strategy_store = stores.strategy_store
        self._signal_store = stores.signal_store
        self._reference_store = stores.reference_store
        self._paper_store = stores.paper_store
        self._account_journal = stores.account_journal
        self._readiness_gate = readiness_gate
        self._panel_builder = panel_builder
        self._lake_query = lake_query
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._clock_fn = resolved_clock_fn
        self._portfolio_netter = (
            portfolio_netter
            if portfolio_netter is not None
            else PortfolioNettingCoordinator(
                stores=stores,
                panel_builder=panel_builder,
                lake_query=lake_query,
                clock_fn=resolved_clock_fn,
            )
        )
        self._rebuilder = AccountLedgerRebuilder()

    def generate_for_date(
        self,
        target_date: date,
        *,
        degraded_datasets: tuple[str, ...] = (),
        only_strategy_ids: frozenset[str] | None = None,
        only_portfolio_ids: frozenset[str] | None = None,
        data_provenance: tuple[tuple[str, str], ...] = (),
    ) -> tuple[
        tuple[EodSignalPackage, ...],
        tuple[EodSignalPackage, ...],
        tuple[SignalPrecheckResult, ...],
    ]:
        """Generate & persist Active strategy packages and netted portfolio packages."""
        clock = QueryClock.post_close(target_date)
        packages: list[EodSignalPackage] = []
        precheck_results: list[SignalPrecheckResult] = []
        pkg_by_strategy: dict[str, EodSignalPackage] = {}
        for spec in self._strategy_store.list_active():
            if (
                only_strategy_ids is not None
                and spec.strategy_id not in only_strategy_ids
            ):
                continue
            pre_read_wms = self._readiness_gate.snapshot_watermarks()
            pkg = self.preview_strategy(
                spec,
                signal_date=target_date,
                watermarks_override=pre_read_wms,
            )
            pkg = self._readiness_gate.apply_metadata(
                pkg,
                spec=spec,
                normalized_degraded=degraded_datasets,
                normalized_provenance=data_provenance,
                watermarks=pre_read_wms,
            )
            current_dd = self._readiness_gate.compute_strategy_drawdown(
                spec.strategy_id,
                clock=clock,
            )
            precheck = self._readiness_gate.evaluate_precheck(
                pkg,
                current_drawdown=current_dd,
                signal_date=target_date,
                max_industry_weight=spec.allocation.max_industry_weight,
            )
            precheck_results.append(precheck)
            if not precheck.passed and precheck.kill_switch_decision is not None:
                logger.warning(
                    "Wave 2 KillSwitch gated strategy",
                    event="wave2_kill_switch_gated",
                    strategy_id=spec.strategy_id,
                    target_date=target_date.isoformat(),
                    level=precheck.kill_switch_decision.level.value,
                    blocked_buy_count=precheck.blocked_buy_count,
                    reason=precheck.kill_switch_decision.reason,
                )
                pkg = self._readiness_gate.apply_metadata(
                    apply_kill_switch_to_package(pkg, precheck),
                    spec=spec,
                    normalized_degraded=degraded_datasets,
                    normalized_provenance=data_provenance,
                    watermarks=pre_read_wms,
                )
            pkg = self._signal_store.save_package(pkg)
            packages.append(pkg)
            pkg_by_strategy[spec.strategy_id] = pkg

        netted_packages = self._portfolio_netter.generate_active_portfolio_packages(
            clock=clock,
            pkg_by_strategy=pkg_by_strategy,
            degraded_datasets=degraded_datasets,
            data_provenance=data_provenance,
            is_partial_emission=only_strategy_ids is not None,
            only_portfolio_ids=only_portfolio_ids,
        )
        return tuple(packages), netted_packages, tuple(precheck_results)

    def preview_strategy(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
        apply_precheck: bool = False,
        watermarks_override: Mapping[str, DatasetWatermarkRow] | None = None,
    ) -> EodSignalPackage:
        """Evaluate one StrategySpec at ``POST_CLOSE(signal_date)`` without saving."""
        clock = QueryClock.post_close(signal_date)
        pre_read_wms = (
            watermarks_override
            if watermarks_override is not None
            else self._readiness_gate.snapshot_watermarks()
        )
        pkg = self._evaluate_signal_package_core(spec, clock=clock)
        pkg = self._readiness_gate.attach_lineage(
            pkg, spec=spec, watermarks=pre_read_wms
        )
        if apply_precheck:
            current_dd = self._readiness_gate.compute_strategy_drawdown(
                spec.strategy_id,
                clock=clock,
            )
            precheck = self._readiness_gate.evaluate_precheck(
                pkg,
                current_drawdown=current_dd,
                signal_date=signal_date,
                max_industry_weight=spec.allocation.max_industry_weight,
            )
            if not precheck.passed and precheck.kill_switch_decision is not None:
                pkg = apply_kill_switch_to_package(pkg, precheck)
        return pkg

    def generate_strategy_package(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
    ) -> EodSignalPackage:
        """Evaluate one Active StrategySpec at POST_CLOSE(signal_date) and persist."""
        pkg = self.preview_strategy(spec, signal_date=signal_date)
        return self._signal_store.save_package(pkg)

    def _evaluate_signal_package_core(
        self,
        spec: StrategySpec,
        *,
        clock: QueryClock,
    ) -> EodSignalPackage:
        """Pure in-memory Wave 2 evaluation at ``clock``."""
        signal_date = clock.as_of_date
        now = self._clock_fn()
        intended_trade_date = next_session_date(self._reference_store, signal_date)
        prior_pkg = self._signal_store.latest_for_strategy(
            spec.strategy_id,
            on_or_before=signal_date - timedelta(days=1),
        )
        prior_holdings: set[int] = (
            {i.instrument_id for i in prior_pkg.items if i.target_weight > 0.0}
            if prior_pkg is not None
            else set()
        )
        prior_weights: dict[int, float] = (
            {
                i.instrument_id: float(i.target_weight)
                for i in prior_pkg.items
                if i.target_weight > 0.0
            }
            if prior_pkg is not None
            else {}
        )

        # Block 3 · Macro defensive cash & April small-cap empty rule
        if spec.regime.macro_regime_filter == "defensive_cash":
            return self._defensive_or_empty_package(
                spec=spec,
                clock=clock,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="macro_defensive_cash_active",
            )
        if (
            spec.regime.april_small_cap_empty
            and intended_trade_date.month == _APRIL_MONTH
        ):
            return self._defensive_or_empty_package(
                spec=spec,
                clock=clock,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="april_small_cap_empty_rule_active",
            )

        compiled = self._compiler.get_or_compile(
            DerivedSpec(
                id=f"strat_v3.{spec.strategy_id}",
                version=spec.version,
                role=DerivedRole.FACTOR,
                materialization_profile=MaterializationProfile.SERIES,
                expression=spec.alpha.composite_expression,
            ),
            membership_column=TRADABLE_MASK_COL,
        )
        mask_cfg = spec_to_mask_config(spec)
        lookback, deps = resolve_signal_lookback_and_deps(
            spec,
            expr_lookback=compiled.analysis.lookback,
            expr_deps=compiled.analysis.dependencies,
        )
        panel_degraded: list[str] = []
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=signal_date,
                end_date=signal_date,
                asset_class=spec.universe.asset_class,
                dependencies=deps,
                lookback_days=lookback,
                instrument_ids=spec.universe.instrument_ids,
                mask_config=mask_cfg,
                degraded_datasets_out=panel_degraded,
            )
        )
        if panel.is_empty():
            return empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="empty_panel",
            )

        masked, _ = apply_tradable_mask(panel, mask_cfg)
        bench_vals: tuple[float, ...] | None = None
        macro_snapshot: MacroRegimeSnapshot | None = None
        if (
            spec.regime.benchmark_ma_window is not None
            or spec.regime.macro_regime_filter == "risk_on_only"
        ):
            bench_vals = self._load_benchmark_regime_series(
                clock=clock,
                window=max(60, int(spec.regime.benchmark_ma_window or 60)),
            )
        if spec.regime.macro_regime_filter == "risk_on_only":
            macro_snapshot = MacroRegimeEvaluator(
                lake_reader=self._panel_builder.aligned_lake_reader,
                reference_store=self._reference_store,
            ).evaluate_date(trade_date=signal_date, clock=clock)
        regime_off_note = evaluate_regime_overlay(
            masked,
            spec=spec,
            signal_date=signal_date,
            benchmark_vals=bench_vals,
            macro_snapshot=macro_snapshot,
        )
        if regime_off_note is not None:
            return self._defensive_or_empty_package(
                spec=spec,
                clock=clock,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note=regime_off_note,
            )

        evaluated = compiled.evaluate(masked, output="__alpha_score__")
        preprocessed = apply_factor_preprocessing(
            evaluated,
            factor_col="__alpha_score__",
            config=spec_to_preprocess_config(spec),
        )
        day_df = preprocessed.filter(pl.col("trade_date") == signal_date)
        if day_df.is_empty():
            return empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="no_bars_on_signal_date",
            )

        stopped_ids = self._evaluate_bound_paper_trailing_stops(
            spec=spec,
            clock=clock,
            masked_panel=masked,
        )
        items = self._build_signal_items(
            spec=spec,
            clock=clock,
            masked_panel=masked,
            day_df=day_df,
            prior_holdings=prior_holdings,
            prior_weights=prior_weights,
            stopped_ids=stopped_ids,
        )
        return EodSignalPackage(
            package_id=package_id(spec.strategy_id, spec.version, signal_date),
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=intended_trade_date,
            spec_hash=spec.spec_hash,
            created_at=now,
            items=items,
            regime_active=True,
            regime_note=(
                f"trailing_stop_exits:{len(stopped_ids)}" if stopped_ids else ""
            ),
            degraded_datasets=tuple(sorted(set(panel_degraded))),
        )

    def _evaluate_bound_paper_trailing_stops(
        self,
        *,
        spec: StrategySpec,
        clock: QueryClock,
        masked_panel: pl.DataFrame,
    ) -> set[int]:
        """Evaluate Block 3 HWM / ATR trailing stops against bound Paper holdings."""
        mode = spec.regime.trailing_stop_mode
        if mode == "none" and spec.regime.trailing_stop_rate is None:
            return set()
        signal_date = clock.as_of_date
        entry_date_by_iid = self._resolve_bound_paper_open_entries(
            spec=spec,
            signal_date=signal_date,
        )
        if not entry_date_by_iid:
            return set()
        peak_close_by_iid, latest_close_by_iid = _load_peak_and_latest_closes(
            self._lake_query,
            entry_date_by_iid=entry_date_by_iid,
            clock=clock,
        )
        atr_by_iid = (
            compute_atr20_by_iid(
                masked_panel,
                instrument_ids=sorted(entry_date_by_iid),
                signal_date=signal_date,
            )
            if mode == "atr_multiple"
            else {}
        )
        return {
            iid
            for iid in entry_date_by_iid
            if is_trailing_stop_breached(
                spec=spec,
                peak_px=peak_close_by_iid.get(iid, 0.0),
                cur_px=latest_close_by_iid.get(iid, 0.0),
                atr_v=atr_by_iid.get(iid, 0.0),
            )
        }

    def _resolve_bound_paper_open_entries(
        self,
        *,
        spec: StrategySpec,
        signal_date: date,
    ) -> dict[int, date]:
        bindings = self._paper_store.list_auto_follow_bindings(
            enabled_only=True, strategy_id=spec.strategy_id
        )
        if not bindings:
            return {}
        acct_id = bindings[0].account_id
        acct = self._account_journal.get_account(acct_id)
        if acct is None:
            return {}
        raw_events = tuple(
            ev
            for ev in self._account_journal.list_events(acct_id)
            if ev.trade_date <= signal_date.isoformat()
        )
        if not raw_events:
            return {}
        snap = self._rebuilder.rebuild(
            account=acct, events=raw_events, as_of=signal_date.isoformat()
        )
        def_id = spec.regime.defensive_asset_instrument_id
        open_iids = {
            int(pos.instrument_id)
            for pos in snap.positions
            if pos.quantity > 0 and (def_id is None or int(pos.instrument_id) != def_id)
        }
        if not open_iids:
            return {}
        return extract_open_entry_dates(raw_events, open_iids)

    def _load_latest_close(self, instrument_id: int, clock: QueryClock) -> float:
        """Only the signal day's visible, unadjusted close can price a signal."""
        if clock.phase != POST_CLOSE:
            raise AppProcessError("防御调仓信号只能使用盘后业务时钟。")
        signal_date = clock.as_of_date
        price = None
        for dataset in ("etf_bar_daily", "eq_bar_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=signal_date,
                end_date=signal_date,
                instrument_ids=[instrument_id],
            )
            if df.is_empty() or not {"instrument_id", "trade_date", "close"}.issubset(
                df.columns
            ):
                continue
            matching = df.filter(
                (pl.col("trade_date") == signal_date)
                & (pl.col("instrument_id") == instrument_id)
            )
            if matching.is_empty():
                continue
            if matching.height == 1:
                price = matching["close"].item()
            break
        return require_signal_reference_price(
            price, instrument_id=instrument_id, signal_date=signal_date
        )

    def _build_defensive_item(
        self,
        *,
        spec: StrategySpec,
        clock: QueryClock,
        def_id: int,
        weight: float,
        prior_holdings: set[int],
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> EodSignalItem:
        signal_date = clock.as_of_date
        meta = inst_meta.get(def_id)
        ref_price = self._load_latest_close(def_id, clock)
        direction: Literal["buy", "sell", "hold"] = (
            "hold" if def_id in prior_holdings else "buy"
        )
        return EodSignalItem(
            signal_id=signal_id(
                spec.strategy_id, spec.version, signal_date, def_id, direction
            ),
            instrument_id=def_id,
            ticker=meta.vendor_code if meta is not None else f"{def_id:06d}",
            name=meta.name if meta is not None else f"Instrument-{def_id}",
            direction=direction,
            target_weight=round(weight, 6),
            score=0.0,
            rank=1,
            reference_price=ref_price,
            is_one_word_limit=False,
            is_suspended=False,
            has_recent_unlock_30d=False,
            industry=(
                meta.etf_category
                if meta is not None and meta.etf_category
                else "DefensiveETF"
            ),
        )

    def _defensive_or_empty_package(
        self,
        *,
        spec: StrategySpec,
        clock: QueryClock,
        intended_trade_date: date,
        now: datetime,
        prior_holdings: set[int],
        regime_note: str,
    ) -> EodSignalPackage:
        signal_date = clock.as_of_date
        def_id = spec.regime.defensive_asset_instrument_id
        if def_id is None:
            return empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=False,
                regime_note=regime_note,
            )
        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        investable = max(0.0, 1.0 - spec.allocation.cash_target)
        items: list[EodSignalItem] = []
        if investable > _EPS:
            items.append(
                self._build_defensive_item(
                    spec=spec,
                    clock=clock,
                    def_id=def_id,
                    weight=investable,
                    prior_holdings=prior_holdings,
                    inst_meta=inst_meta,
                )
            )
        ind_map = load_industry_map(self._lake_query, clock)
        for iid in sorted(prior_holdings):
            if iid == def_id:
                continue
            meta = inst_meta.get(iid)
            ref_price = self._load_latest_close(iid, clock)
            items.append(
                EodSignalItem(
                    signal_id=signal_id(
                        spec.strategy_id, spec.version, signal_date, iid, "sell"
                    ),
                    instrument_id=iid,
                    ticker=meta.vendor_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    direction="sell",
                    target_weight=0.0,
                    score=0.0,
                    rank=9999,
                    reference_price=ref_price,
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry=ind_map.get(iid, "Unclassified"),
                )
            )
        return EodSignalPackage(
            package_id=package_id(spec.strategy_id, spec.version, signal_date),
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=intended_trade_date,
            spec_hash=spec.spec_hash,
            created_at=now,
            items=tuple(items),
            regime_active=False,
            regime_note=f"{regime_note}|defensive_asset:{def_id}",
        )

    def _build_signal_items(
        self,
        *,
        spec: StrategySpec,
        clock: QueryClock,
        masked_panel: pl.DataFrame,
        day_df: pl.DataFrame,
        prior_holdings: set[int],
        prior_weights: dict[int, float] | None = None,
        stopped_ids: set[int] | None = None,
    ) -> tuple[EodSignalItem, ...]:
        signal_date = clock.as_of_date
        stopped_set = stopped_ids or set()
        eligible_df = day_df.filter(pl.col(TRADABLE_MASK_COL).fill_null(False))
        eligible_df = apply_market_cap_bounds(
            eligible_df,
            min_market_cap=spec.universe.min_market_cap,
            max_market_cap=spec.universe.max_market_cap,
        )
        eligible_df = apply_filter_rules(
            eligible_df,
            spec.alpha.filter_rules,
            column_resolver=normalize_dsl_column_name,
        )
        row_by_id: dict[int, dict[str, object]] = {
            int(r["instrument_id"]): r for r in day_df.iter_rows(named=True)
        }
        def_id = spec.regime.defensive_asset_instrument_id
        scores: dict[int, float] = {}
        for row in eligible_df.iter_rows(named=True):
            iid = int(row["instrument_id"])
            if (def_id is not None and iid == def_id) or iid in stopped_set:
                continue
            raw_s = row.get("__alpha_score__")
            if raw_s is not None:
                scores[iid] = float(raw_s)

        equity_prior = {
            i
            for i in prior_holdings
            if (def_id is None or i != def_id) and i not in stopped_set
        }
        ranked = rank_scores(scores)
        buffer_res = apply_buffer_selection(
            current_holdings=equity_prior,
            ranked_candidates=ranked,
            enter_rank=spec.allocation.enter_rank,
            exit_rank=spec.allocation.exit_rank,
            target_count=spec.allocation.enter_rank,
        )
        rank_by_id = {c.instrument_id: c.rank for c in ranked}
        selected = buffer_res.selected
        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, clock)
        weights_by_id = compute_target_weights(
            selected=selected,
            scores=scores,
            panel=masked_panel,
            signal_date=signal_date,
            spec=spec,
            prior_weights=prior_weights,
            industry_map=ind_map,
        )
        weights_by_id, defensive_alloc = apply_defensive_and_vol_target(
            weights_by_id=weights_by_id,
            spec=spec,
            masked_panel=masked_panel,
            signal_date=signal_date,
            stopped_set=stopped_set,
            prior_weights=prior_weights,
        )

        kept_selected = tuple(
            iid for iid in selected if weights_by_id.get(iid, 0.0) > _EPS
        )
        dropped_holdings = tuple(
            iid
            for iid in selected
            if weights_by_id.get(iid, 0.0) <= _EPS and iid in prior_holdings
        )
        items: list[EodSignalItem] = [
            build_equity_signal_item(
                spec=spec,
                signal_date=signal_date,
                data=EquitySignalRowInput(
                    iid=iid,
                    direction="hold" if iid in prior_holdings else "buy",
                    target_weight=weights_by_id.get(iid, 0.0),
                    score=scores.get(iid, 0.0),
                    rank=rank_by_id.get(iid, 9999),
                    row=row_by_id.get(iid, {}),
                    meta=inst_meta.get(iid),
                    industry=ind_map.get(iid, "Unclassified"),
                ),
            )
            for iid in kept_selected
        ]
        if def_id is not None and defensive_alloc > _EPS:
            items.append(
                self._build_defensive_item(
                    spec=spec,
                    clock=clock,
                    def_id=def_id,
                    weight=defensive_alloc,
                    prior_holdings=prior_holdings,
                    inst_meta=inst_meta,
                )
            )
        elif def_id is not None and def_id in prior_holdings:
            items.append(
                self._build_defensive_exit_item(
                    spec=spec,
                    clock=clock,
                    def_id=def_id,
                    inst_meta=inst_meta,
                )
            )
        exited_all = tuple(
            dict.fromkeys((*buffer_res.exited, *dropped_holdings, *sorted(stopped_set)))
        )
        items.extend(
            build_equity_signal_item(
                spec=spec,
                signal_date=signal_date,
                data=EquitySignalRowInput(
                    iid=iid,
                    direction="sell",
                    target_weight=0.0,
                    score=scores.get(iid, 0.0),
                    rank=rank_by_id.get(iid, 9999),
                    row=row_by_id.get(iid, {}),
                    meta=inst_meta.get(iid),
                    industry=ind_map.get(iid, "Unclassified"),
                ),
            )
            for iid in exited_all
        )
        return tuple(items)

    def _build_defensive_exit_item(
        self,
        *,
        spec: StrategySpec,
        clock: QueryClock,
        def_id: int,
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> EodSignalItem:
        signal_date = clock.as_of_date
        meta = inst_meta.get(def_id)
        ref_price = self._load_latest_close(def_id, clock)
        return EodSignalItem(
            signal_id=signal_id(
                spec.strategy_id, spec.version, signal_date, def_id, "sell"
            ),
            instrument_id=def_id,
            ticker=meta.vendor_code if meta is not None else f"{def_id:06d}",
            name=meta.name if meta is not None else f"Instrument-{def_id}",
            direction="sell",
            target_weight=0.0,
            score=0.0,
            rank=9999,
            reference_price=ref_price,
            is_one_word_limit=False,
            is_suspended=False,
            has_recent_unlock_30d=False,
            industry=(
                meta.etf_category
                if meta is not None and meta.etf_category
                else "DefensiveETF"
            ),
        )

    def _load_benchmark_regime_series(
        self,
        *,
        clock: QueryClock,
        window: int,
    ) -> tuple[float, ...] | None:
        signal_date = clock.as_of_date
        csi_iid = self._reference_store.resolve_instrument_id("000300.SH")
        if csi_iid is None:
            return None
        try:
            idx_df = self._lake_query.query(
                "idx_bar_daily",
                clock=clock,
                start_date=signal_date - timedelta(days=int(window * 2) + 30),
                end_date=signal_date,
                instrument_ids=[csi_iid],
            )
        except Exception:
            return None
        if idx_df.is_empty() or not {"trade_date", "close"}.issubset(idx_df.columns):
            return None
        sub = (
            idx_df.sort("trade_date")
            .unique(subset=["trade_date"], keep="last")
            .sort("trade_date")
        )
        if sub.is_empty():
            return None
        vals = [
            float(v)
            for v in sub["close"].to_list()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0.0
        ]
        return tuple(vals) if vals else None
