"""The trading calendar, eligible instruments and rules used by Track 2."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Literal

from ditto_backtest.errors import BacktestError
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.errors import FeaturesError
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.contracts import CompiledDerivedExpression
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    panel_history_start,
    panel_reference_inputs,
)
from ditto_features.panel.pipeline import wrap_compile_error
from ditto_features.panel.tradable_mask import TRADABLE_MASK_COL
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import json_dumps_bytes
from ditto_strategy.macro_regime import macro_reference_ids
from ditto_strategy.specs.models import StrategySpec

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppValidationError,
)
from ditto_application.processes.backtest_lake.lake_corporate_actions import (
    conversion_declaration_checksum,
    resolve_lake_benchmark,
    resolve_lake_roster,
    rule_declaration_hashes,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    extra_filter_dependencies,
)

RISK_ON_MAX_WINDOW = 60
RISK_PARITY_LOOKBACK = 60
ATR_WINDOW = 20
VOL_TARGET_WINDOW = 20
_CALENDAR_BUFFER_DAYS = 31


def shift_days_clamped(anchor: date, delta_days: int) -> date:
    max_ord = date.max.toordinal()
    return date.fromordinal(max(1, min(max_ord, anchor.toordinal() + delta_days)))


def track2_asset_class(spec: StrategySpec) -> Literal["stock", "etf"]:
    return "etf" if spec.universe.asset_class == "etf" else "stock"


def _required_lookback(spec: StrategySpec, expr_lookback: int) -> int:
    lookback = max(expr_lookback, 20)
    if spec.regime.benchmark_ma_window is not None:
        lookback = max(lookback, int(spec.regime.benchmark_ma_window) + 5)
    if spec.regime.macro_regime_filter == "risk_on_only":
        lookback = max(lookback, RISK_ON_MAX_WINDOW + 5)
    if spec.regime.trailing_stop_mode == "atr_multiple":
        lookback = max(lookback, ATR_WINDOW + 5)
    if spec.regime.target_vol_annual is not None:
        lookback = max(lookback, VOL_TARGET_WINDOW + 5)
    if spec.allocation.allocation_method in {
        "risk_parity",
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    }:
        lookback = max(lookback, RISK_PARITY_LOOKBACK + 5)
    return lookback


@dataclass(frozen=True, slots=True)
class Track2SignalPlan:
    compiled: CompiledDerivedExpression
    dependencies: tuple[str, ...]
    lookback: int

    def benchmark_start(self, start: date) -> date:
        return shift_days_clamped(start, -(int(self.lookback * 1.6) + 30))

    def reference_digest(
        self, market: LakeMarketReader, spec: StrategySpec, start: date, cutoff: date
    ) -> str:
        # The panel and benchmark reach further back than the settlement provider.
        first = min(
            self.benchmark_start(start),
            panel_history_start(start, self.lookback, spec.universe.asset_class),
        )
        inputs = panel_reference_inputs(
            market.reference_store,
            asset_class=spec.universe.asset_class,
            dependencies=self.dependencies,
        )
        inputs["calendar"] = [
            d.isoformat() for d in market.open_trading_dates(first, cutoff)
        ]
        if spec.regime.macro_regime_filter == "risk_on_only":
            inputs["regime"] = macro_reference_ids(market.reference_store)
        return sha256(json_dumps_bytes(inputs, sort_keys=True)).hexdigest()


def track2_signal_plan(spec: StrategySpec) -> Track2SignalPlan:
    compiler = ExpressionCompiler()
    try:
        compiled = compiler.get_or_compile(
            DerivedSpec(
                id=f"strategy_v3_track2.{spec.strategy_id}",
                version=spec.version,
                role=DerivedRole.FACTOR,
                materialization_profile=MaterializationProfile.SERIES,
                expression=spec.alpha.composite_expression,
            ),
            membership_column=TRADABLE_MASK_COL,
        )
    except ExpressionCompileError as exc:
        err = wrap_compile_error(exc)
        raise AppValidationError(
            str(err),
            error_code=err.error_code,
            details=err.details,
        ) from exc

    deps = tuple(
        dict.fromkeys(
            (
                *compiled.analysis.dependencies,
                *extra_filter_dependencies(
                    min_market_cap=spec.universe.min_market_cap,
                    max_market_cap=spec.universe.max_market_cap,
                    filter_rules=spec.alpha.filter_rules,
                ),
            )
        )
    )
    return Track2SignalPlan(
        compiled, deps, _required_lookback(spec, compiled.analysis.lookback)
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Track2Roster:
    """A defensive instrument can be priced without being eligible for ranking."""

    rows: list[InstrumentMasterRow]
    stock_ids: list[int]
    etf_ids: list[int]
    eligible_ids: list[int]


def track2_roster(
    *,
    spec: StrategySpec,
    start_date: date,
    cutoff: date,
    lake_market: LakeMarketReader,
) -> Track2Roster:
    rows = list(
        resolve_lake_roster(
            lake_market,
            asset_class=track2_asset_class(spec),
            start=start_date,
            end=cutoff,
            instrument_ids=spec.universe.instrument_ids,
        )
    )
    eligible = [row.instrument_id for row in rows]
    def_id = spec.regime.defensive_asset_instrument_id
    if def_id is not None and all(row.instrument_id != def_id for row in rows):
        def_row = lake_market.reference_store.get_instrument(def_id)
        if def_row is None:
            raise AppCommandError(
                f"defensive_asset_instrument_id not in instrument master: {def_id}"
            )
        rows.append(def_row)
    stock_ids = sorted(row.instrument_id for row in rows if row.asset_class != "etf")
    etf_ids = sorted(row.instrument_id for row in rows if row.asset_class == "etf")
    return Track2Roster(
        rows=rows, stock_ids=stock_ids, etf_ids=etf_ids, eligible_ids=eligible
    )


def track2_calendar_bounds(
    lake_market: LakeMarketReader,
    start_date: date,
    cutoff: date,
) -> tuple[date, str]:
    cal_min, cal_max = lake_market.reference_store.calendar_bounds()
    warmup_start_d = shift_days_clamped(start_date, -45)
    if cal_min is not None and warmup_start_d < cal_min:
        warmup_start_d = cal_min
    warmup_start_d = min(warmup_start_d, start_date)
    calendar_end_d = shift_days_clamped(cutoff, _CALENDAR_BUFFER_DAYS)
    if cal_max is not None and calendar_end_d > cal_max:
        calendar_end_d = cal_max
    return warmup_start_d, max(calendar_end_d, cutoff).isoformat()


def track2_reference_digest(
    market: LakeMarketReader,
    rows: Sequence[InstrumentMasterRow],
    sessions: Sequence[str],
    benchmark: tuple[int | None, str | None],
    conversion_checksum: str | None,
    signal_reference: str | None,
) -> str:
    """Do not rely on a catalog generation for independently editable reference data."""
    inputs = {
        "instruments": rows,
        "signals": signal_reference,
        "schedule": sessions,
        "benchmark": benchmark,
        "rules": rule_declaration_hashes(market),
        "conversions": conversion_checksum,
    }
    return sha256(json_dumps_bytes(inputs, sort_keys=True)).hexdigest()


def current_reference_inputs(
    market: LakeMarketReader,
    spec: StrategySpec,
    start: date,
    cutoff: date,
    *,
    plan: Track2SignalPlan | None = None,
) -> tuple[str, list[int]]:
    roster = track2_roster(
        spec=spec, start_date=start, cutoff=cutoff, lake_market=market
    )
    warmup, end = track2_calendar_bounds(market, start, cutoff)
    sessions = market.open_trading_dates(warmup, date.fromisoformat(end))
    return track2_reference_digest(
        market,
        roster.rows,
        [d.isoformat() for d in sessions],
        resolve_lake_benchmark(market, "000300.SH"),
        conversion_declaration_checksum(market) if roster.etf_ids else None,
        (plan or track2_signal_plan(spec)).reference_digest(
            market, spec, start, cutoff
        ),
    ), roster.eligible_ids


@dataclass(frozen=True, slots=True)
class AcceptedBacktestInputs:
    """Admission evidence for an initial run, before its exact read set is known."""

    generation: int
    reference: str
    sources: dict[str, str]

    @classmethod
    def parse(cls, raw: object) -> AcceptedBacktestInputs:
        if isinstance(raw, dict):
            generation = raw.get("generation")
            reference = raw.get("reference")
            sources = raw.get("sources")
            if (
                type(generation) is int
                and generation > 0
                and isinstance(reference, str)
                and re.fullmatch("[0-9a-f]{64}", reference)
                and isinstance(sources, dict)
                and sources
                and all(
                    isinstance(key, str)
                    and isinstance(value, str)
                    and re.fullmatch("[0-9a-f]{64}", value)
                    for key, value in sources.items()
                )
            ):
                return cls(generation, reference, sources)
        raise AppConflictError("受理时的回测输入凭证已损坏。")

    @staticmethod
    def _sources(
        market: LakeMarketReader,
        panel: FactorPanelBuilder,
        plan: Track2SignalPlan,
        keys: Iterable[str] | None = None,
    ) -> dict[str, str]:
        query = market.lake_query
        sources = (
            query.dataset_revisions() if keys is None else query.dataset_revisions(keys)
        )
        for name, revision in panel.external_signal_revisions(
            plan.dependencies
        ).items():
            sources[f"ext.{name}"] = sha256(json_dumps_bytes(revision)).hexdigest()
        return sources

    def verify_sources(
        self,
        market: LakeMarketReader,
        panel: FactorPanelBuilder,
        plan: Track2SignalPlan,
        keys: Iterable[str],
    ) -> None:
        current = self._sources(market, panel, plan, keys)
        if any(self.sources.get(key) != value for key, value in current.items()):
            raise AppConflictError("回测输入在受理后发生变化。请重新提交。")

    def verify_observed(
        self,
        market: LakeMarketReader,
        panel: FactorPanelBuilder,
        plan: Track2SignalPlan,
        reference: str,
    ) -> None:
        windows = market.lake_query.observed_partition_windows()
        if reference != self.reference or not windows:
            raise AppConflictError("实际读取的输入与受理时不一致。")
        self.verify_sources(market, panel, plan, windows)

    @classmethod
    def capture(
        cls,
        market: LakeMarketReader,
        panel: FactorPanelBuilder,
        spec: StrategySpec,
        start: date,
        cutoff: date,
    ) -> AcceptedBacktestInputs:
        generation = market.lake_query.latest_generation_id()
        if generation < 1:
            raise AppConflictError("尚无可核实的行情代际。")
        plan = track2_signal_plan(spec)
        try:
            reference, _ = current_reference_inputs(
                market, spec, start, cutoff, plan=plan
            )
            sources = cls._sources(market, panel, plan)
        except (BacktestError, FeaturesError, OSError) as exc:
            raise AppConflictError("回测输入缺失或不可读。") from exc
        require_lake_generation(market.lake_query.latest_generation_id(), generation)
        return cls(generation, reference, sources)


def track2_input_digest(
    spec: StrategySpec,
    reference: str,
    sessions: Sequence[str],
    partitions: dict[str, dict[str, str]],
) -> str:
    """Compare the authorized inputs to the bytes used by this execution."""
    inputs = (spec.spec_hash, reference, sessions, partitions)
    return sha256(json_dumps_bytes(inputs, sort_keys=True)).hexdigest()
