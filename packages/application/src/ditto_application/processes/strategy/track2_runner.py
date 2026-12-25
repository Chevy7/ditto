"""Real Track 2 event-driven backtest runner for 5-block StrategySpec."""

from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal, Protocol, cast

import numpy as np
import numpy.typing as npt
import polars as pl
from ditto_analysis.review_cockpit.alpha_waterfall import (
    DriftBlockedOrder,
    DriftTradeFill,
)
from ditto_analysis.validation.deflated_sharpe import (
    DeflatedSharpeResult,
    compute_deflated_sharpe,
)
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import ProviderBackedDataFeed, SnapshotProviders
from ditto_backtest.lake_provider import (
    LakeBacktestDataProvider,
    build_lake_etf_instrument_rules,
    build_lake_instrument_rules,
    build_lake_mixed_instrument_rules,
    load_lake_cash_dividends,
    load_lake_etf_reference,
    load_lake_etf_share_conversions,
    load_lake_stock_status,
    resolve_lake_benchmark,
    resolve_lake_roster,
)
from ditto_backtest.paid_rights import PaidRightsPolicy, PaidRightsTerms
from ditto_backtest.simulation import BrokerageModel, SlippageModel
from ditto_backtest.simulation.fill import AShareFillModel
from ditto_backtest.simulation.settlement import AShareSettlementModel
from ditto_backtest.statistics import BacktestReport
from ditto_backtest.steps import StepContext
from ditto_backtest.tearsheet_analytics import build_tearsheet_analytics
from ditto_backtest.vectorized.engine import select_rebalance_mask
from ditto_backtest.vectorized.models import (
    TRADING_DAYS_PER_YEAR,
    VectorizedBacktestResult,
)
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_types import AdjType
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_execution.reality.fee import AShareFeeModel
from ditto_execution.rules import InMemoryRuleProvider
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.panel_builder import PanelBuildRequest
from ditto_features.panel.pipeline import (
    apply_factor_preprocessing,
    wrap_compile_error,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    apply_tradable_mask,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.strategy import ImpactModel
from ditto_kernel.trading import FeeModel, InstrumentRules
from ditto_platform.foundation import json_dumps
from ditto_portfolio.accounting import Account, CashBook
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    extract_causal_return_scenarios,
    solve_turnover_penalized_weights,
)
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    IndustryConcentrationPreCheck,
    LotSizeCheck,
    NoShortSellCheck,
    PreTradeRiskCheck,
    PriceValidityCheck,
)
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.parameters import canonical_parameter_hash
from ditto_strategy.alpha.pipeline import StrategyInputBundle, StrategyPipeline
from ditto_strategy.decision_core import (
    CoreAllocationMethod,
    clamp_target_weights,
    compute_raw_allocation_weights,
)
from ditto_strategy.macro_regime import evaluate_macro_risk_off_map
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.specs.buffer import apply_buffer_selection, rank_scores
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import (
    StrategySpecStorePort,
    deserialize_strategy_spec,
    serialize_strategy_spec,
)

from ditto_application.contracts.core import CostConfig
from ditto_application.contracts.drift_backtest import IsolatedTrack2Snapshot
from ditto_application.exceptions import (
    AppCommandError,
    AppFieldError,
    AppNotFoundError,
    AppProcessError,
    AppValidationError,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestService,
    BacktestServiceConfig,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    FastScreenOutput,
    extra_filter_dependencies,
    mask_ineligible_scores,
)
from ditto_application.processes.execution.eod_signal_overlays import (
    spec_to_mask_config,
    spec_to_preprocess_config,
)
from ditto_application.processes.execution.fee_override import (
    OverrideFeeModel,
    build_slippage_model,
)
from ditto_application.processes.strategy.inputs import RuleTriggerSummary

__all__ = [
    "RuleTriggerSummary",
    "Track2IsolatedSnapshotRequest",
    "Track2RunOutput",
    "Track2RunRequest",
    "canonical_spec_hex64",
    "precompile_strategy_spec_alpha",
    "resolve_backtest_clock_cutoff",
    "resolve_strategy_spec",
    "run_strategy_track2",
    "run_strategy_track2_isolated",
    "run_strategy_v3_track2_isolated_snapshot",
]

_ZERO_TOL = 1e-12
_DEFAULT_STAMP_DUTY = 0.0005
_DEFAULT_TRANSFER_FEE = 0.00001
_ONE_WORD_TOL = 1e-9
_MIN_VOL_FLOOR = 1e-6
_SHA256_HEX_LEN = 64
_ISO_MONTH_END = 7
_STOCK_MIN_COMMISSION = 5.0
_ETF_MIN_COMMISSION = 0.0
_BREADTH_MA_WINDOW = 20
_BREADTH_MIN_SAMPLES = 5
_RISK_ON_MAX_WINDOW = 60
_RISK_ON_MIN_SAMPLES = 5
_RISK_PARITY_LOOKBACK = 60
_ATR_WINDOW = 20
_ATR_MIN_SAMPLES = 2
_VOL_TARGET_WINDOW = 20
_VOL_TARGET_MIN_OBS = 5
_CALENDAR_BUFFER_DAYS = 31
_SETTLEMENT_PAD_DAYS = 5
_WEEKEND_WEEKDAY = 5


@dataclass(frozen=True, slots=True)
class Track2RunRequest:
    """Bundled inputs for running a real Track 2 verification on StrategySpec."""

    spec: StrategySpec
    start_date: date
    end_date: date
    as_of_date: date | None
    initial_cash: float
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    run_id: str | None = None
    parent_run_id: str = ""
    cost_config: CostConfig | None = None
    code_version: str = ""
    report_request_hash: str = ""
    replay_frozen_inputs: bool = False
    paid_rights: tuple[PaidRightsTerms, ...] = ()
    paid_rights_policy: PaidRightsPolicy = PaidRightsPolicy.SUBSCRIBE_AFFORDABLE


@dataclass(frozen=True, slots=True)
class Track2RunOutput:
    """Full Track 2 verification outcome with persisted run_id & rule triggers."""

    run_id: str
    engine_track: Literal["track2"]
    verified_spec_hash: str
    screen: FastScreenOutput
    rule_triggers: RuleTriggerSummary
    total_trades: int
    final_nav: float


class _RunListerProtocol(Protocol):
    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        mode: str | None = None,
        status: str | None = None,
    ) -> list[StrategyRunRecord]: ...


@dataclass(slots=True)
class _StrategyRuleCounters:
    breadth_de_risk_days: int = 0
    macro_de_risk_days: int = 0
    benchmark_ma_de_risk_days: int = 0
    april_empty_days: int = 0
    trailing_stop_exits: int = 0
    vol_target_de_risk_days: int = 0
    single_weight_cap_clips: int = 0
    min_weight_drops: int = 0


@dataclass(frozen=True, slots=True)
class _CausalContextData:
    scores_by_date: dict[str, dict[int, float]]
    vol20_by_date: dict[str, dict[int, float]]
    atr20_by_date: dict[str, dict[int, float]]
    industry_by_date: dict[str, dict[int, str]]
    close_history_dates: tuple[str, ...]
    close_history_ids: tuple[int, ...]
    close_history_idx: dict[str, int]
    close_id_col: dict[int, int]
    close_matrix: npt.NDArray[np.float64]
    breadth_by_date: dict[str, float]
    bench_below_by_date: dict[str, bool]
    macro_risk_off_by_date: dict[str, bool]
    one_word_bars: frozenset[tuple[str, int]]


@dataclass(frozen=True, slots=True)
class _Track2Env:
    data_feed: ProviderBackedDataFeed
    brokerage: BacktestBrokerage
    rule_provider: InMemoryRuleProvider
    fee_model: FeeModel
    slippage_model: SlippageModel
    display_map: dict[InstrumentId, str]
    window_dates: tuple[str, ...]
    next_session_map: dict[str, str]
    benchmark_id: InstrumentId | None = None


class _PassThroughWeightStage:
    """Minimal DecisionStage passing pre-validated (instrument_id, weight) through."""

    @property
    def name(self) -> str:
        return "strategy_v3_weights"

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        _ = context
        return frame


class _StrategyLakeProvider(LakeBacktestDataProvider):
    """LakeBacktestDataProvider using open_trading_dates directly for StrategyV3."""

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        open_days = self._lake_market.open_trading_dates(
            date.fromisoformat(start), date.fromisoformat(end)
        )
        return pl.DataFrame(
            {"trade_date": [d.isoformat() for d in open_days]},
            schema={"trade_date": pl.String},
        )


def _shift_days_clamped(anchor: date, delta_days: int) -> date:
    max_ord = date.max.toordinal()
    return date.fromordinal(max(1, min(max_ord, anchor.toordinal() + delta_days)))


def canonical_spec_hex64(spec_hash: str) -> str:
    """Return a 64-character lowercase hex digest for a StrategySpec spec_hash."""
    candidate = spec_hash.rsplit(":", 1)[-1].lower()
    if len(candidate) == _SHA256_HEX_LEN and all(
        c in "0123456789abcdef" for c in candidate
    ):
        return candidate
    return hashlib.sha256(spec_hash.encode("utf-8")).hexdigest()


def resolve_backtest_clock_cutoff(
    start_date: date,
    end_date: date,
    *,
    as_of_date: date | None = None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
) -> tuple[QueryClock, date]:
    """Resolve PIT QueryClock and visible trading cutoff without date underflow."""
    if phase not in {"PRE_OPEN", "POST_CLOSE"}:
        raise AppValidationError(
            f"Invalid phase: {phase!r}",
            error_code="INVALID_QUERY_PHASE",
            field_errors=(
                AppFieldError(
                    pointer="/phase",
                    code="INVALID_QUERY_PHASE",
                    detail="Expected PRE_OPEN or POST_CLOSE",
                ),
            ),
        )
    if start_date > end_date:
        raise AppValidationError(
            f"日期范围无效: start_date={start_date} > end_date={end_date}",
            error_code="INVALID_DATE_RANGE",
            field_errors=(
                AppFieldError(
                    pointer="/end_date",
                    code="INVALID_DATE_RANGE",
                    detail="end_date must be on or after start_date",
                ),
            ),
        )
    effective_as_of = as_of_date or end_date
    if phase == "PRE_OPEN":
        if effective_as_of == date.min:
            raise AppValidationError(
                "as_of_date/phase cutoff cannot precede start_date",
                error_code="INVALID_DATE_RANGE",
                field_errors=(
                    AppFieldError(
                        pointer="/as_of_date",
                        code="INVALID_DATE_RANGE",
                        detail="PRE_OPEN cutoff precedes minimum representable date",
                    ),
                ),
            )
        clock = QueryClock.pre_open(effective_as_of)
        max_visible = effective_as_of - timedelta(days=1)
    else:
        clock = QueryClock.post_close(effective_as_of)
        max_visible = effective_as_of
    cutoff = min(end_date, max_visible)
    if cutoff < start_date:
        raise AppValidationError(
            "as_of_date/phase cutoff cannot precede start_date",
            error_code="INVALID_DATE_RANGE",
            field_errors=(
                AppFieldError(
                    pointer="/as_of_date",
                    code="INVALID_DATE_RANGE",
                    detail="Visible QueryClock cutoff precedes start_date",
                ),
            ),
        )
    return clock, cutoff


def resolve_strategy_spec(
    store: StrategySpecStorePort,
    *,
    strategy_id: str,
    strategy_version: int | None = None,
    strategy_spec_json: str | None = None,
    expected_spec_hash: str | None = None,
) -> StrategySpec:
    """Resolve an active/latest, version-pinned, or snapshotted 5-block StrategySpec."""
    if strategy_spec_json is not None:
        spec = deserialize_strategy_spec(strategy_spec_json)
    elif strategy_version is not None:
        if type(strategy_version) is not int or strategy_version <= 0:
            raise AppValidationError(
                "strategy_version must be a positive integer",
                error_code="INVALID_STRATEGY_VERSION",
                details={"field": "strategy_version"},
            )
        found = store.get(strategy_id, version=strategy_version)
        if found is None:
            raise AppNotFoundError(
                f"Strategy version not found: {strategy_id} v{strategy_version}",
                error_code="STRATEGY_VERSION_NOT_FOUND",
                details={
                    "strategy_id": strategy_id,
                    "strategy_version": strategy_version,
                },
            )
        spec = found
    else:
        found = store.get_active(strategy_id) or store.get(strategy_id)
        if found is None:
            raise AppNotFoundError(
                f"Strategy not found: {strategy_id}",
                error_code="STRATEGY_NOT_FOUND",
                details={"strategy_id": strategy_id},
            )
        spec = found

    if expected_spec_hash is not None and expected_spec_hash not in {
        spec.spec_hash,
        canonical_spec_hex64(spec.spec_hash),
    }:
        raise AppProcessError(
            f"Pinned strategy spec_hash mismatch for {strategy_id}: "
            f"expected {expected_spec_hash}, got {spec.spec_hash}"
        )
    return spec


def precompile_strategy_spec_alpha(
    spec: StrategySpec,
    *,
    compiler: ExpressionCompiler | None = None,
) -> None:
    """Validate and precompile a 5-block StrategySpec composite factor expression."""
    active_compiler = compiler if compiler is not None else ExpressionCompiler()
    try:
        active_compiler.get_or_compile(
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


def _is_april_date(day_str: str) -> bool:
    return len(day_str) >= _ISO_MONTH_END and day_str[5:7] == "04"


def _has_prior_identical_run(
    run_service: object,
    *,
    strategy_id: str,
    spec_hash: str,
    start_date: date,
    end_date: date,
    exclude_run_id: str | None = None,
) -> bool:
    """Check persisted completed runs so restarts do not inflate DSR N."""
    if not hasattr(run_service, "list_runs"):
        return False
    lister = cast(_RunListerProtocol, run_service)
    start_s = start_date.isoformat()
    end_s = end_date.isoformat()
    hex_hash = canonical_spec_hex64(spec_hash)
    for rec in lister.list_runs(strategy_id=strategy_id, status="completed"):
        if exclude_run_id is not None and rec.run_id == exclude_run_id:
            continue
        if not rec.config_json:
            continue
        try:
            decoded: object = json.loads(rec.config_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(decoded, dict):
            continue
        cfg = cast("dict[str, object]", decoded)
        if (
            (
                cfg.get("verified_spec_hash") == spec_hash
                or cfg.get("spec_hash") in {spec_hash, hex_hash}
            )
            and cfg.get("start_date") == start_s
            and cfg.get("end_date") == end_s
        ):
            return True
    return False


def _required_lookback(spec: StrategySpec, expr_lookback: int) -> int:
    lookback = max(expr_lookback, 20)
    if spec.regime.benchmark_ma_window is not None:
        lookback = max(lookback, int(spec.regime.benchmark_ma_window) + 5)
    if spec.regime.macro_regime_filter == "risk_on_only":
        lookback = max(lookback, _RISK_ON_MAX_WINDOW + 5)
    if spec.regime.trailing_stop_mode == "atr_multiple":
        lookback = max(lookback, _ATR_WINDOW + 5)
    if spec.regime.target_vol_annual is not None:
        lookback = max(lookback, _VOL_TARGET_WINDOW + 5)
    if spec.allocation.allocation_method in {
        "risk_parity",
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    }:
        lookback = max(lookback, _RISK_PARITY_LOOKBACK + 5)
    return lookback


def _build_causal_context(
    *,
    spec: StrategySpec,
    dual_speed: DualSpeedBacktestService,
    clock: QueryClock,
    start_date: date,
    cutoff: date,
) -> _CausalContextData:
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

    mask_cfg = spec_to_mask_config(spec)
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
    panel = dual_speed.panel_builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=start_date,
            end_date=cutoff,
            asset_class=spec.universe.asset_class,
            dependencies=deps,
            lookback_days=_required_lookback(spec, compiled.analysis.lookback),
            instrument_ids=spec.universe.instrument_ids,
            mask_config=mask_cfg,
        )
    )
    if panel.is_empty():
        raise AppCommandError(
            f"no market panel rows available for {spec.strategy_id} "
            f"in {start_date.isoformat()}..{cutoff.isoformat()}"
        )

    masked, _ = apply_tradable_mask(panel, mask_cfg)
    evaluated = compiled.evaluate(masked, output="factor_value")
    preprocessed = apply_factor_preprocessing(
        evaluated,
        factor_col="factor_value",
        config=spec_to_preprocess_config(spec),
    )
    in_win = preprocessed.filter(
        (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= cutoff)
    )
    eligible = mask_ineligible_scores(
        in_win,
        factor_col="factor_value",
        min_market_cap=spec.universe.min_market_cap,
        max_market_cap=spec.universe.max_market_cap,
        filter_rules=spec.alpha.filter_rules,
    )

    scores_by_date: dict[str, dict[int, float]] = {}
    if not eligible.is_empty():
        valid_scores = eligible.filter(
            pl.col("factor_value").is_not_null() & pl.col("factor_value").is_finite()
        ).select("trade_date", "instrument_id", "factor_value")
        for row in valid_scores.iter_rows(named=True):
            day_s = str(row["trade_date"])
            scores_by_date.setdefault(day_s, {})[int(row["instrument_id"])] = float(
                row["factor_value"]
            )

    close_col = next(
        (
            c
            for c in ("adj_close", "market.close", "eq.close", "etf.close", "close")
            if c in masked.columns
        ),
        "close",
    )
    hist = masked.filter(pl.col("trade_date") <= cutoff).sort(
        ["instrument_id", "trade_date"]
    )
    vol20_by_date, close_dates, close_ids, close_mat = _extract_vol_and_close_history(
        hist, close_col=close_col, start_date=start_date
    )
    atr20_by_date = _extract_atr20_map(hist, close_col=close_col, start_date=start_date)
    industry_by_date = _extract_industry_by_date(in_win)
    breadth_by_date = _extract_breadth_map(hist, close_col=close_col)
    lb_days = _required_lookback(spec, compiled.analysis.lookback)
    bench_start = _shift_days_clamped(start_date, -(int(lb_days * 1.6) + 30))
    bench_map = dual_speed.panel_builder.load_benchmark_close_series(
        clock=clock,
        start_date=bench_start,
        end_date=cutoff,
    )
    bench_series = (
        pl.DataFrame(
            {
                "trade_date": list(bench_map.keys()),
                "close": list(bench_map.values()),
            }
        )
        if bench_map
        else None
    )
    bench_below, macro_off = _extract_index_regime_maps(
        hist,
        close_col=close_col,
        benchmark_ma_window=spec.regime.benchmark_ma_window,
        macro_regime_filter=spec.regime.macro_regime_filter,
        benchmark_series=bench_series,
    )
    if spec.regime.macro_regime_filter == "risk_on_only" and close_dates:
        macro_dates = [
            date.fromisoformat(d_s)
            for d_s in close_dates
            if start_date <= date.fromisoformat(d_s) <= cutoff
        ]
        risk_off_map = evaluate_macro_risk_off_map(
            lake_reader=dual_speed.panel_builder.aligned_lake_reader,
            reference_store=dual_speed.panel_builder.reference_store,
            dates=macro_dates,
            clock=clock,
        )
        if risk_off_map is not None:
            macro_off = {day.isoformat(): flag for day, flag in risk_off_map.items()}
    return _CausalContextData(
        scores_by_date=scores_by_date,
        vol20_by_date=vol20_by_date,
        atr20_by_date=atr20_by_date,
        industry_by_date=industry_by_date,
        close_history_dates=close_dates,
        close_history_ids=close_ids,
        close_history_idx={d: i for i, d in enumerate(close_dates)},
        close_id_col={iid: j for j, iid in enumerate(close_ids)},
        close_matrix=close_mat,
        breadth_by_date=breadth_by_date,
        bench_below_by_date=bench_below,
        macro_risk_off_by_date=macro_off,
        one_word_bars=_extract_one_word_bars(in_win),
    )


def _extract_vol_and_close_history(
    hist: pl.DataFrame,
    *,
    close_col: str,
    start_date: date,
) -> tuple[
    dict[str, dict[int, float]],
    tuple[str, ...],
    tuple[int, ...],
    npt.NDArray[np.float64],
]:
    vol20_by_date: dict[str, dict[int, float]] = {}
    if hist.is_empty() or close_col not in hist.columns:
        return vol20_by_date, (), (), np.empty((0, 0), dtype=np.float64)

    with_vol = hist.with_columns(
        pl.col(close_col)
        .cast(pl.Float64, strict=False)
        .pct_change()
        .over("instrument_id")
        .rolling_std(window_size=20, min_samples=2)
        .over("instrument_id")
        .alias("__vol20__")
    )
    vol_win = with_vol.filter(
        (pl.col("trade_date") >= start_date)
        & pl.col("__vol20__").is_not_null()
        & pl.col("__vol20__").is_finite()
    ).select("trade_date", "instrument_id", "__vol20__")
    for row in vol_win.iter_rows(named=True):
        vol20_by_date.setdefault(str(row["trade_date"]), {})[
            int(row["instrument_id"])
        ] = float(row["__vol20__"])

    dates = tuple(
        sorted(str(d) for d in hist.get_column("trade_date").unique().to_list())
    )
    iids = tuple(
        sorted(int(x) for x in hist.get_column("instrument_id").unique().to_list())
    )
    d_idx = {d: i for i, d in enumerate(dates)}
    i_idx = {iid: j for j, iid in enumerate(iids)}
    mat = np.full((len(dates), len(iids)), np.nan, dtype=np.float64)
    for row in hist.select("trade_date", "instrument_id", close_col).iter_rows(
        named=True
    ):
        val = row[close_col]
        if val is not None:
            ti = d_idx.get(str(row["trade_date"]))
            ci = i_idx.get(int(row["instrument_id"]))
            if ti is not None and ci is not None:
                mat[ti, ci] = float(val)
    return vol20_by_date, dates, iids, mat


def _extract_atr20_map(
    hist: pl.DataFrame,
    *,
    close_col: str,
    start_date: date,
) -> dict[str, dict[int, float]]:
    atr_by_date: dict[str, dict[int, float]] = {}
    if hist.is_empty() or close_col not in hist.columns:
        return atr_by_date
    close_e = pl.col(close_col).cast(pl.Float64, strict=False)
    prev_c = close_e.shift(1).over("instrument_id")
    high_col = next(
        (
            c
            for c in ("market.high", "eq.high", "etf.high", "high")
            if c in hist.columns
        ),
        None,
    )
    low_col = next(
        (c for c in ("market.low", "eq.low", "etf.low", "low") if c in hist.columns),
        None,
    )
    if high_col is not None and low_col is not None:
        high_e = pl.col(high_col).cast(pl.Float64, strict=False)
        low_e = pl.col(low_col).cast(pl.Float64, strict=False)
        hl = (high_e - low_e).abs()
        hc = (high_e - prev_c).abs()
        lc = (low_e - prev_c).abs()
        tr_expr = (
            pl.when(prev_c.is_not_null())
            .then(pl.max_horizontal(hl, hc, lc))
            .otherwise(hl)
        )
    else:
        tr_expr = (close_e - prev_c).abs()

    with_atr = hist.with_columns(tr_expr.alias("__tr__")).with_columns(
        pl.col("__tr__")
        .rolling_mean(window_size=_ATR_WINDOW, min_samples=_ATR_MIN_SAMPLES)
        .over("instrument_id")
        .alias("__atr20__")
    )
    atr_win = with_atr.filter(
        (pl.col("trade_date") >= start_date)
        & pl.col("__atr20__").is_not_null()
        & pl.col("__atr20__").is_finite()
        & (pl.col("__atr20__") > _ZERO_TOL)
    ).select("trade_date", "instrument_id", "__atr20__")
    for row in atr_win.iter_rows(named=True):
        atr_by_date.setdefault(str(row["trade_date"]), {})[
            int(row["instrument_id"])
        ] = float(row["__atr20__"])
    return atr_by_date


def _extract_industry_by_date(frame: pl.DataFrame) -> dict[str, dict[int, str]]:
    ind_by_date: dict[str, dict[int, str]] = {}
    if frame.is_empty() or "industry" not in frame.columns:
        return ind_by_date
    sub = frame.filter(pl.col("industry").is_not_null()).select(
        "trade_date", "instrument_id", "industry"
    )
    for row in sub.iter_rows(named=True):
        label = str(row["industry"]).strip()
        if label:
            ind_by_date.setdefault(str(row["trade_date"]), {})[
                int(row["instrument_id"])
            ] = label
    return ind_by_date


def _compute_portfolio_vol_annual_from_causal(
    *,
    causal: _CausalContextData,
    day_s: str,
    selected_ids: Sequence[int],
    weights: npt.NDArray[np.float64],
) -> float:
    active_idx = [
        idx
        for idx, w in enumerate(weights)
        if math.isfinite(float(w)) and float(w) > _ZERO_TOL
    ]
    if not active_idx:
        return 0.0
    act_ids = [selected_ids[idx] for idx in active_idx]
    w_act = np.asarray([float(weights[idx]) for idx in active_idx], dtype=np.float64)
    t_idx = causal.close_history_idx.get(day_s)
    if t_idx is not None and all(i in causal.close_id_col for i in act_ids):
        cols = [causal.close_id_col[i] for i in act_ids]
        start = max(0, t_idx - _VOL_TARGET_WINDOW)
        close_win = causal.close_matrix[start : t_idx + 1, cols]
        if close_win.shape[0] >= _VOL_TARGET_MIN_OBS + 1:
            prev = close_win[:-1]
            curr = close_win[1:]
            valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
            if int(np.count_nonzero(np.any(valid, axis=1))) >= _VOL_TARGET_MIN_OBS:
                rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
                port_rets = rets @ w_act
                daily_std = float(np.std(port_rets, ddof=1))
                if math.isfinite(daily_std) and daily_std > _ZERO_TOL:
                    return daily_std * math.sqrt(TRADING_DAYS_PER_YEAR)
    vols = causal.vol20_by_date.get(day_s, {})
    raw_v = np.asarray([vols.get(i, 0.02) for i in act_ids], dtype=np.float64)
    safe_v = np.where(np.isfinite(raw_v) & (raw_v > _MIN_VOL_FLOOR), raw_v, 0.02)
    return math.sqrt(float(np.sum((w_act * safe_v) ** 2))) * math.sqrt(
        TRADING_DAYS_PER_YEAR
    )


def _extract_breadth_map(hist: pl.DataFrame, *, close_col: str) -> dict[str, float]:
    breadth_by_date: dict[str, float] = {}
    if hist.is_empty() or close_col not in hist.columns:
        return breadth_by_date
    with_ma = hist.with_columns(
        pl.col(close_col)
        .cast(pl.Float64, strict=False)
        .rolling_mean(window_size=_BREADTH_MA_WINDOW, min_samples=_BREADTH_MIN_SAMPLES)
        .over("instrument_id")
        .alias("__ma20__")
    )
    tradable_expr = (
        pl.col(TRADABLE_MASK_COL).fill_null(False)
        if TRADABLE_MASK_COL in with_ma.columns
        else pl.lit(True)
    )
    valid_b = with_ma.filter(
        tradable_expr
        & pl.col("__ma20__").is_not_null()
        & pl.col(close_col).is_not_null()
    )
    if valid_b.is_empty():
        return breadth_by_date
    grouped = (
        valid_b.with_columns(
            (pl.col(close_col) > pl.col("__ma20__")).cast(pl.Float64).alias("__up")
        )
        .group_by("trade_date")
        .agg(pl.col("__up").mean().alias("__breadth"))
    )
    for row in grouped.iter_rows(named=True):
        bval = row["__breadth"]
        if bval is not None:
            breadth_by_date[str(row["trade_date"])] = float(bval)
    return breadth_by_date


def _rolling_below_ma_map(
    dates: Sequence[str],
    vals: npt.NDArray[np.float64],
    *,
    window: int,
    min_samples: int,
) -> dict[str, bool]:
    valid = np.isfinite(vals) & (vals > _ZERO_TOL)
    cs_v = np.cumsum(np.where(valid, vals, 0.0))
    cs_c = np.cumsum(valid.astype(np.int64))
    w_sum = cs_v.copy()
    w_cnt = cs_c.copy()
    if vals.size > window:
        w_sum[window:] = cs_v[window:] - cs_v[:-window]
        w_cnt[window:] = cs_c[window:] - cs_c[:-window]
    w_ma = np.where(w_cnt >= min_samples, w_sum / np.maximum(w_cnt, 1), np.nan)
    return {
        day_s: bool(vals[i] < w_ma[i])
        for i, day_s in enumerate(dates)
        if valid[i] and math.isfinite(float(w_ma[i]))
    }


def _equal_weight_return_series(
    hist: pl.DataFrame,
    *,
    close_col: str,
) -> tuple[list[str], np.ndarray]:
    """Build a scale-invariant equal-weighted adjusted return index (base 1.0)."""
    rets = (
        hist.select(
            "instrument_id",
            "trade_date",
            pl.col(close_col).cast(pl.Float64, strict=False).alias("_px"),
        )
        .filter(pl.col("_px").is_not_null() & (pl.col("_px") > _ZERO_TOL))
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (pl.col("_px") / pl.col("_px").shift(1).over("instrument_id") - 1.0).alias(
                "_ret"
            )
        )
        .group_by("trade_date")
        .agg(pl.col("_ret").mean().alias("_mean_ret"))
        .sort("trade_date")
    )
    if rets.is_empty():
        return [], np.empty(0, dtype=np.float64)
    dates = [str(d) for d in rets["trade_date"].to_list()]
    vals = np.empty(len(dates), dtype=np.float64)
    level = 1.0
    for i, r in enumerate(rets["_mean_ret"].to_list()):
        if r is not None and math.isfinite(float(r)):
            level *= max(1e-6, 1.0 + float(r))
        vals[i] = level
    return dates, vals


def _extract_index_regime_maps(
    hist: pl.DataFrame,
    *,
    close_col: str,
    benchmark_ma_window: int | None,
    macro_regime_filter: str,
    benchmark_series: pl.DataFrame | None = None,
) -> tuple[dict[str, bool], dict[str, bool]]:
    if hist.is_empty() or close_col not in hist.columns:
        return {}, {}
    if (
        benchmark_series is not None
        and not benchmark_series.is_empty()
        and {"trade_date", "close"}.issubset(benchmark_series.columns)
    ):
        bsorted = (
            benchmark_series.select(
                "trade_date",
                pl.col("close").cast(pl.Float64, strict=False).alias("__idx"),
            )
            .drop_nulls("__idx")
            .sort("trade_date")
            .unique(subset=["trade_date"], keep="last")
        )
        idx_dates = [str(d) for d in bsorted["trade_date"].to_list()]
        idx_vals = bsorted["__idx"].to_numpy().astype(np.float64)
    else:
        idx_dates, idx_vals = _equal_weight_return_series(hist, close_col=close_col)
    if not idx_dates:
        return {}, {}
    bench_below: dict[str, bool] = {}
    if benchmark_ma_window is not None:
        bwin = max(2, int(benchmark_ma_window))
        bench_below = _rolling_below_ma_map(
            idx_dates, idx_vals, window=bwin, min_samples=bwin
        )
    macro_off: dict[str, bool] = {}
    if macro_regime_filter == "risk_on_only":
        macro_off = _rolling_below_ma_map(
            idx_dates,
            idx_vals,
            window=_RISK_ON_MAX_WINDOW,
            min_samples=_RISK_ON_MIN_SAMPLES,
        )
    return bench_below, macro_off


def _extract_one_word_bars(frame: pl.DataFrame) -> frozenset[tuple[str, int]]:
    if frame.is_empty():
        return frozenset()
    if "is_one_word_limit" in frame.columns:
        ow = frame.filter(pl.col("is_one_word_limit").fill_null(False)).select(
            "trade_date", "instrument_id"
        )
        return frozenset(
            (str(r["trade_date"]), int(r["instrument_id"]))
            for r in ow.iter_rows(named=True)
        )
    if {"high", "low", "close", "up_limit", "down_limit"}.issubset(frame.columns):
        ow = frame.filter(
            (pl.col("high") > 0)
            & ((pl.col("high") - pl.col("low")).abs() <= _ONE_WORD_TOL)
            & (
                (pl.col("close") >= pl.col("up_limit") - _MIN_VOL_FLOOR)
                | (pl.col("close") <= pl.col("down_limit") + _MIN_VOL_FLOOR)
            )
        ).select("trade_date", "instrument_id")
        return frozenset(
            (str(r["trade_date"]), int(r["instrument_id"]))
            for r in ow.iter_rows(named=True)
        )
    return frozenset()


def _solve_cvxpy_day_weights(
    *,
    spec: StrategySpec,
    day_s: str,
    selected_ids: Sequence[int],
    scores: Mapping[int, float],
    causal: _CausalContextData,
    current_weights_by_id: Mapping[int, float] | None,
    investable: float,
) -> npt.NDArray[np.float64]:
    t_idx = causal.close_history_idx.get(day_s)
    vols = causal.vol20_by_date.get(day_s, {})
    fallback_v = np.asarray([vols.get(i, 0.02) for i in selected_ids], dtype=np.float64)
    scenario_returns: npt.NDArray[np.float64] | None = None
    if t_idx is not None and all(i in causal.close_id_col for i in selected_ids):
        cols = [causal.close_id_col[i] for i in selected_ids]
        start = max(0, t_idx - _RISK_PARITY_LOOKBACK)
        close_win = causal.close_matrix[start : t_idx + 1, cols]
        cov = estimate_causal_covariance(close_win, fallback_vol=fallback_v)
        if spec.allocation.allocation_method == "cvxpy_cvar":
            scenario_returns = extract_causal_return_scenarios(close_win)
    else:
        safe = np.where(
            np.isfinite(fallback_v) & (fallback_v > _MIN_VOL_FLOOR), fallback_v, 0.02
        )
        cov = np.diag(safe * safe)
    cur_map = current_weights_by_id or {}
    ind_map = causal.industry_by_date.get(day_s, {})
    industries = tuple(ind_map.get(i) or None for i in selected_ids)
    opt_method: Literal["mvo", "historical_cvar", "risk_parity"] = (
        "historical_cvar"
        if spec.allocation.allocation_method == "cvxpy_cvar"
        else (
            "risk_parity"
            if spec.allocation.allocation_method == "cvxpy_risk_parity"
            else "mvo"
        )
    )
    opt_res = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=tuple(int(i) for i in selected_ids),
            scores=tuple(float(scores[i]) for i in selected_ids),
            covariance=cov,
            current_weights=tuple(float(cur_map.get(i, 0.0)) for i in selected_ids),
            industries=industries,
            cash_target=max(0.0, 1.0 - investable),
            max_single_weight=spec.allocation.max_single_weight,
            min_weight=spec.allocation.min_weight,
            max_industry_weight=spec.allocation.max_industry_weight,
            turnover_penalty_lambda=spec.allocation.turnover_penalty_lambda,
            source_snapshot_id=f"strategy-v3:{spec.strategy_id}:{day_s}",
            method=opt_method,
            scenario_returns=scenario_returns,
        )
    )
    return np.asarray(opt_res.weights, dtype=np.float64)


def _compute_raw_weights_for_day(
    *,
    spec: StrategySpec,
    day_s: str,
    selected_ids: Sequence[int],
    scores: Mapping[int, float],
    causal: _CausalContextData,
    current_weights_by_id: Mapping[int, float] | None = None,
    investable: float = 1.0,
) -> npt.NDArray[np.float64]:
    k = len(selected_ids)
    if k == 0:
        return np.zeros(0, dtype=np.float64)
    method = spec.allocation.allocation_method
    if method in {
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    }:
        return _solve_cvxpy_day_weights(
            spec=spec,
            day_s=day_s,
            selected_ids=selected_ids,
            scores=scores,
            causal=causal,
            current_weights_by_id=current_weights_by_id,
            investable=investable,
        )
    core_method: CoreAllocationMethod = (
        method
        if method in ("equal_weight", "score_weight", "inverse_vol", "risk_parity")
        else "equal_weight"
    )
    score_arr = np.asarray([float(scores[i]) for i in selected_ids], dtype=np.float64)
    vols = causal.vol20_by_date.get(day_s, {})
    vol_arr = np.asarray(
        [float(vols.get(i, 0.02)) for i in selected_ids], dtype=np.float64
    )
    close_win: npt.NDArray[np.float64] | None = None
    if core_method == "risk_parity":
        t_idx = causal.close_history_idx.get(day_s)
        if t_idx is not None and all(i in causal.close_id_col for i in selected_ids):
            cols = [causal.close_id_col[i] for i in selected_ids]
            start = max(0, t_idx - _RISK_PARITY_LOOKBACK)
            close_win = causal.close_matrix[start : t_idx + 1, cols]
    return compute_raw_allocation_weights(
        method=core_method,
        scores=score_arr,
        volatilities=vol_arr,
        close_window=close_win,
        risk_parity_lookback=_RISK_PARITY_LOOKBACK,
    )


def _evaluate_regime_gate(
    *,
    spec: StrategySpec,
    decision_date: str,
    exec_date: str,
    causal: _CausalContextData,
    counters: _StrategyRuleCounters,
) -> bool:
    if spec.regime.macro_regime_filter == "defensive_cash":
        counters.macro_de_risk_days += 1
        return True
    if spec.regime.macro_regime_filter == "risk_on_only" and (
        causal.macro_risk_off_by_date.get(decision_date, False)
    ):
        counters.macro_de_risk_days += 1
        return True
    if spec.regime.april_small_cap_empty and (
        _is_april_date(exec_date) or _is_april_date(decision_date)
    ):
        counters.april_empty_days += 1
        return True
    if spec.regime.breadth_min_ratio is not None:
        bval = causal.breadth_by_date.get(decision_date)
        if (
            bval is not None
            and math.isfinite(bval)
            and bval < spec.regime.breadth_min_ratio
        ):
            counters.breadth_de_risk_days += 1
            return True
    if spec.regime.benchmark_ma_window is not None and causal.bench_below_by_date.get(
        decision_date, False
    ):
        counters.benchmark_ma_de_risk_days += 1
        return True
    return False


class _StrategyBundlePlanner:
    """Stateful per-day decision planner bridging 5-block StrategyV3 to Track 2."""

    def __init__(
        self,
        *,
        spec: StrategySpec,
        run_id: str,
        window_dates: tuple[str, ...],
        next_session_map: Mapping[str, str],
        causal: _CausalContextData,
        counters: _StrategyRuleCounters,
    ) -> None:
        self._spec = spec
        self._run_id = run_id
        self._next_session_map = next_session_map
        self._causal = causal
        self._counters = counters
        rebal_mask = select_rebalance_mask(
            window_dates,
            spec.allocation.rebalance_freq,
            spec.allocation.rebalance_interval_days,
        )
        self._rebal_dates = {
            day
            for day, active in zip(window_dates, rebal_mask, strict=True)
            if bool(active)
        }
        self._peak_close: dict[int, float] = {}
        self._empty_inst = pl.DataFrame(
            schema={"instrument_id": pl.Int64, "weight": pl.Float64}
        )
        self._empty_mkt = pl.DataFrame(
            schema={"instrument_id": pl.Int64, "close": pl.Float64}
        )

    def _is_stop_triggered(
        self,
        *,
        close_px: float,
        prev_peak: float,
        atr_val: float | None,
    ) -> bool:
        mode = self._spec.regime.trailing_stop_mode
        stop_val = self._spec.regime.trailing_stop_value
        if mode == "hwm_pct" and stop_val is not None:
            return close_px <= prev_peak * (1.0 - stop_val) + _ZERO_TOL
        if mode == "atr_multiple" and stop_val is not None:
            if atr_val is None or not math.isfinite(atr_val) or atr_val <= _ZERO_TOL:
                return False
            return close_px <= (prev_peak - stop_val * atr_val) + _ZERO_TOL
        stop_rate = self._spec.regime.trailing_stop_rate
        return (
            stop_rate is not None
            and close_px <= prev_peak * (1.0 - stop_rate) + _ZERO_TOL
        )

    def _resolve_tracking_close(
        self,
        iid: int,
        *,
        day_row_idx: int | None,
        ctx: StepContext,
    ) -> float | None:
        # Prefer split/dividend-adjusted close from causal close_matrix so
        # corporate actions never fabricate fake drawdowns or stop-outs.
        if day_row_idx is not None:
            col_idx = self._causal.close_id_col.get(iid)
            if col_idx is not None:
                adj_val = float(self._causal.close_matrix[day_row_idx, col_idx])
                if math.isfinite(adj_val) and adj_val > _ZERO_TOL:
                    return adj_val
        bar = ctx.bars.get(InstrumentId(iid))
        if bar is None or not math.isfinite(bar.close) or bar.close <= _ZERO_TOL:
            return None
        return bar.close

    def _update_peaks_and_stops(self, ctx: StepContext) -> tuple[set[int], set[int]]:
        account = ctx.account_view
        held_ids = (
            {int(iid) for iid, pos in account.positions.items() if pos.quantity > 0}
            if account is not None
            else set()
        )
        for stale in list(self._peak_close):
            if stale not in held_ids:
                del self._peak_close[stale]

        stopped: set[int] = set()
        def_id = self._spec.regime.defensive_asset_instrument_id
        day_s = ctx.time_context.trade_date
        atr_day = self._causal.atr20_by_date.get(day_s, {})
        day_row_idx = self._causal.close_history_idx.get(day_s)
        for iid in held_ids:
            if def_id is not None and iid == def_id:
                continue
            track_px = self._resolve_tracking_close(
                iid, day_row_idx=day_row_idx, ctx=ctx
            )
            if track_px is None:
                continue
            prev_peak = self._peak_close.get(iid, track_px)
            if self._is_stop_triggered(
                close_px=track_px,
                prev_peak=prev_peak,
                atr_val=atr_day.get(iid),
            ):
                stopped.add(iid)
            self._peak_close[iid] = max(prev_peak, track_px)
        return held_ids, stopped

    def _bundle_from_weights(
        self, day_s: str, weights_map: Mapping[int, float]
    ) -> StrategyInputBundle:
        if not weights_map:
            inst_df = self._empty_inst
        else:
            sorted_items = sorted(weights_map.items())
            inst_df = pl.DataFrame(
                {
                    "instrument_id": [i for i, _ in sorted_items],
                    "weight": [float(w) for _, w in sorted_items],
                },
                schema={"instrument_id": pl.Int64, "weight": pl.Float64},
            )
        return StrategyInputBundle(
            trade_date=day_s,
            strategy_id=self._spec.strategy_id,
            run_id=self._run_id,
            instruments=inst_df,
            market_data=self._empty_mkt,
            require_canonical_target_ids=True,
        )

    def _finalize_weights(
        self,
        *,
        day_s: str,
        selected: Sequence[int],
        raw_w: npt.NDArray[np.float64],
        investable: float,
    ) -> tuple[npt.NDArray[np.float64], float]:
        if self._spec.allocation.allocation_method in {
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        }:
            min_w = float(self._spec.allocation.min_weight)
            if min_w > _ZERO_TOL:
                dropped = int(np.count_nonzero((raw_w > _ZERO_TOL) & (raw_w < min_w)))
                self._counters.min_weight_drops += dropped
                final_w = np.where(raw_w >= min_w, raw_w, 0.0)
            else:
                final_w = raw_w.copy()
        else:
            ind_map = causal_ind = self._causal.industry_by_date.get(day_s, {})
            industries = (
                tuple(causal_ind.get(i) for i in selected)
                if self._spec.allocation.max_industry_weight is not None and ind_map
                else None
            )
            clamped = clamp_target_weights(
                raw_w,
                cash_target=max(0.0, 1.0 - investable),
                max_single_weight=self._spec.allocation.max_single_weight,
                min_weight=self._spec.allocation.min_weight,
                max_industry_weight=self._spec.allocation.max_industry_weight,
                industries=industries,
                redistribute_cap_excess=True,
            )
            final_w = clamped.weights
            self._counters.single_weight_cap_clips += (
                clamped.single_weight_cap_clips + clamped.industry_cap_clips
            )
            self._counters.min_weight_drops += clamped.min_weight_drops

        target_vol = self._spec.regime.target_vol_annual
        if target_vol is None or target_vol <= _ZERO_TOL:
            return final_w, 0.0
        pre_sum = float(np.sum(final_w))
        if pre_sum <= _ZERO_TOL:
            return final_w, 0.0
        realized_vol = _compute_portfolio_vol_annual_from_causal(
            causal=self._causal,
            day_s=day_s,
            selected_ids=selected,
            weights=final_w,
        )
        if realized_vol <= target_vol + _ZERO_TOL:
            return final_w, 0.0
        scaled = final_w * (target_vol / realized_vol)
        self._counters.vol_target_de_risk_days += 1
        return scaled, max(0.0, pre_sum - float(np.sum(scaled)))

    def _compute_rebalance_targets(
        self,
        *,
        ctx: StepContext,
        day_s: str,
        exec_date: str,
        held_ids: set[int],
        stopped_ids: set[int],
    ) -> dict[int, float]:
        investable = max(0.0, 1.0 - float(self._spec.allocation.cash_target))
        def_id = self._spec.regime.defensive_asset_instrument_id
        def_fallback = (
            {def_id: investable}
            if def_id is not None and investable > _ZERO_TOL
            else {}
        )
        if _evaluate_regime_gate(
            spec=self._spec,
            decision_date=day_s,
            exec_date=exec_date,
            causal=self._causal,
            counters=self._counters,
        ):
            return def_fallback

        day_scores_raw = self._causal.scores_by_date.get(day_s, {})
        day_scores = (
            {i: s for i, s in day_scores_raw.items() if i != def_id}
            if def_id is not None
            else day_scores_raw
        )
        if not day_scores:
            return {}

        equity_held = {i for i in held_ids if def_id is None or i != def_id}
        buf = apply_buffer_selection(
            current_holdings=equity_held,
            ranked_candidates=rank_scores(day_scores),
            enter_rank=self._spec.allocation.enter_rank,
            exit_rank=self._spec.allocation.exit_rank,
        )
        if stopped_ids:
            self._counters.trailing_stop_exits += len(stopped_ids)
        selected = [iid for iid in buf.selected if iid not in stopped_ids]
        if not selected:
            return def_fallback

        cur_weights_raw = (
            ctx.account_view.position_weights()
            if ctx.account_view is not None
            else None
        )
        cur_weights_by_id = (
            {int(iid): float(w) for iid, w in cur_weights_raw.items()}
            if cur_weights_raw
            else {}
        )
        raw_w = _compute_raw_weights_for_day(
            spec=self._spec,
            day_s=day_s,
            selected_ids=selected,
            scores=day_scores,
            causal=self._causal,
            current_weights_by_id=cur_weights_by_id,
            investable=investable,
        )
        final_w, defensive_alloc = self._finalize_weights(
            day_s=day_s, selected=selected, raw_w=raw_w, investable=investable
        )
        targets = {
            iid: float(w)
            for iid, w in zip(selected, final_w, strict=True)
            if float(w) > _ZERO_TOL
        }
        if def_id is not None and defensive_alloc > _ZERO_TOL:
            targets[def_id] = targets.get(def_id, 0.0) + defensive_alloc
        return targets

    def __call__(self, ctx: StepContext) -> StrategyInputBundle:
        day_s = ctx.time_context.trade_date
        exec_date = self._next_session_map.get(day_s, day_s)
        day_ind = self._causal.industry_by_date.get(day_s)
        if day_ind:
            ctx.instrument_industries = {
                InstrumentId(iid): label for iid, label in day_ind.items()
            }
        held_ids, stopped_ids = self._update_peaks_and_stops(ctx)
        def_id = self._spec.regime.defensive_asset_instrument_id
        equity_held = {i for i in held_ids if def_id is None or i != def_id}
        is_rebal = day_s in self._rebal_dates
        april_force = (
            self._spec.regime.april_small_cap_empty
            and (_is_april_date(exec_date) or _is_april_date(day_s))
            and bool(equity_held)
        )
        if not is_rebal and not april_force and not stopped_ids:
            return StrategyInputBundle(
                trade_date=day_s,
                strategy_id=self._spec.strategy_id,
                run_id=self._run_id,
                instruments=self._empty_inst,
                market_data=self._empty_mkt,
                decision_data_unavailable=True,
            )

        if not is_rebal and not april_force and stopped_ids:
            self._counters.trailing_stop_exits += len(stopped_ids)
            raw_weights = (
                ctx.account_view.position_weights()
                if ctx.account_view is not None
                else None
            )
            cur_weights = raw_weights or {}
            kept = {
                int(iid): float(w)
                for iid, w in cur_weights.items()
                if int(iid) not in stopped_ids and w > _ZERO_TOL
            }
            def_id = self._spec.regime.defensive_asset_instrument_id
            if def_id is not None:
                freed = sum(
                    float(w)
                    for iid, w in cur_weights.items()
                    if int(iid) in stopped_ids and w > _ZERO_TOL
                )
                investable = max(0.0, 1.0 - float(self._spec.allocation.cash_target))
                headroom = max(0.0, investable - sum(kept.values()))
                add_def = min(freed, headroom)
                if add_def > _ZERO_TOL:
                    kept[int(def_id)] = kept.get(int(def_id), 0.0) + add_def
            return self._bundle_from_weights(day_s, kept)

        targets = self._compute_rebalance_targets(
            ctx=ctx,
            day_s=day_s,
            exec_date=exec_date,
            held_ids=held_ids,
            stopped_ids=stopped_ids,
        )
        return self._bundle_from_weights(day_s, targets)


def _extend_settlement_calendar(
    open_days: Sequence[str], end_date: date
) -> tuple[str, ...]:
    days = list(open_days)
    last_d = date.fromisoformat(days[-1]) if days else end_date
    anchor = max(last_d, end_date)
    if anchor == date.max:
        return tuple(days)
    cur = _shift_days_clamped(anchor, 1)
    added = 0
    while added < _SETTLEMENT_PAD_DAYS:
        if cur.weekday() < _WEEKEND_WEEKDAY:
            days.append(cur.isoformat())
            added += 1
        if cur == date.max:
            break
        cur = _shift_days_clamped(cur, 1)
    return tuple(days)


def _classify_block_reason(
    reason: str | None,
    *,
    is_one_word_bar: bool,
) -> Literal["susp", "one_word", "limit", "adv", "none"]:
    if not reason:
        return "none"
    if reason in {"suspended", "zero_volume"}:
        return "susp"
    if reason in {"one_word_limit_up_no_buy", "one_word_limit_down_no_sell"}:
        return "one_word"
    if reason in {"limit_up_no_buy", "limit_down_no_sell"}:
        return "one_word" if is_one_word_bar else "limit"
    if reason == "adv_participation_cap":
        return "adv"
    return "none"


def _aggregate_rule_triggers(
    *,
    report: BacktestReport,
    counters: _StrategyRuleCounters,
    one_word_bars: frozenset[tuple[str, int]],
) -> RuleTriggerSummary:
    counts = {"susp": 0, "one_word": 0, "limit": 0, "adv": 0}
    for rec in report.pre_trade_log:
        if rec.decision != "rejected":
            continue
        kind = _classify_block_reason(
            rec.reason,
            is_one_word_bar=(rec.trade_date, int(rec.instrument_id)) in one_word_bars,
        )
        if kind != "none":
            counts[kind] += 1

    for gap in report.order_execution_gaps or ():
        kind = _classify_block_reason(
            gap.reason,
            is_one_word_bar=(gap.trade_date, int(gap.instrument_id)) in one_word_bars,
        )
        if kind != "none":
            counts[kind] += 1

    return RuleTriggerSummary(
        breadth_de_risk_days=counters.breadth_de_risk_days,
        macro_de_risk_days=counters.macro_de_risk_days,
        benchmark_ma_de_risk_days=counters.benchmark_ma_de_risk_days,
        april_empty_days=counters.april_empty_days,
        trailing_stop_exits=counters.trailing_stop_exits,
        vol_target_de_risk_days=counters.vol_target_de_risk_days,
        single_weight_cap_clips=counters.single_weight_cap_clips,
        min_weight_drops=counters.min_weight_drops,
        suspension_deferrals=counts["susp"],
        one_word_limit_blocks=counts["one_word"],
        limit_blocks=counts["limit"],
        adv_capped_orders=counts["adv"],
    )


def _report_to_vectorized_result(
    *,
    report: BacktestReport,
    initial_cash: float,
    triggers: RuleTriggerSummary,
    elapsed_ms: float,
) -> VectorizedBacktestResult:
    dates = tuple(day for day, _ in report.nav_series)
    navs = tuple(float(v) for _, v in report.nav_series)
    daily_rets: list[float] = []
    prev = initial_cash
    for nav_val in navs:
        ret = (nav_val - prev) / prev if prev > _ZERO_TOL else 0.0
        daily_rets.append(float(ret) if math.isfinite(ret) else 0.0)
        prev = nav_val

    alpha = report.alpha_stats
    total_return = (
        (report.final_nav / initial_cash - 1.0) if initial_cash > _ZERO_TOL else 0.0
    )
    blocked_total = (
        triggers.suspension_deferrals
        + triggers.one_word_limit_blocks
        + triggers.limit_blocks
    )
    return VectorizedBacktestResult(
        dates=dates,
        nav=navs,
        daily_returns=tuple(daily_rets),
        total_return=total_return,
        annual_return=alpha.annualized_return / 100.0,
        annual_volatility=alpha.annualized_volatility / 100.0,
        sharpe=alpha.sharpe_ratio,
        max_drawdown=alpha.max_drawdown / 100.0,
        calmar=alpha.calmar_ratio,
        total_turnover=alpha.total_turnover,
        total_fees=alpha.total_fees,
        total_slippage=alpha.total_slippage,
        cost_drag_pct=alpha.cost_drag,
        blocked_buys=blocked_total,
        blocked_sells=0,
        adv_capped_orders=triggers.adv_capped_orders,
        elapsed_ms=elapsed_ms,
        single_weight_cap_clips=triggers.single_weight_cap_clips,
        min_weight_drops=triggers.min_weight_drops,
        breadth_de_risk_days=triggers.breadth_de_risk_days,
        april_empty_days=triggers.april_empty_days,
        benchmark_ma_off_days=triggers.benchmark_ma_de_risk_days,
        macro_defensive_days=triggers.macro_de_risk_days,
        trailing_stop_exits=triggers.trailing_stop_exits,
        vol_target_de_risk_days=triggers.vol_target_de_risk_days,
    )


def _resolve_track2_roster(
    *,
    spec: StrategySpec,
    asset_class: Literal["stock", "etf"],
    start_date: date,
    cutoff: date,
    lake_market: LakeMarketReader,
) -> tuple[list[InstrumentMasterRow], list[int], list[int]]:
    rows = list(
        resolve_lake_roster(
            lake_market,
            asset_class=asset_class,
            start=start_date,
            end=cutoff,
            instrument_ids=spec.universe.instrument_ids,
        )
    )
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
    return rows, stock_ids, etf_ids


def _build_track2_rule_provider(
    *,
    lake_market: LakeMarketReader,
    roster_rows: Sequence[InstrumentMasterRow],
    id_map: Mapping[str, InstrumentId],
    period: tuple[str, str],
    all_trading_days: list[str],
    commission_rate: float,
) -> InMemoryRuleProvider:
    warmup_start_s, cutoff_s = period
    stock_ids = [row.instrument_id for row in roster_rows if row.asset_class != "etf"]
    etf_ids = [row.instrument_id for row in roster_rows if row.asset_class == "etf"]
    if stock_ids and etf_ids:
        etf_ref = load_lake_etf_reference(
            lake_market, id_map=id_map, instrument_ids=etf_ids
        )
        return build_lake_mixed_instrument_rules(
            roster_rows,
            start=warmup_start_s,
            end=cutoff_s,
            trading_days=all_trading_days,
            commission_rate=commission_rate,
            etf_reference=etf_ref,
        )
    if etf_ids:
        etf_ref = load_lake_etf_reference(
            lake_market, id_map=id_map, instrument_ids=etf_ids
        )
        return build_lake_etf_instrument_rules(
            roster_rows,
            start=warmup_start_s,
            end=cutoff_s,
            trading_days=all_trading_days,
            commission_rate=commission_rate,
            etf_reference=etf_ref,
        )
    return build_lake_instrument_rules(
        roster_rows,
        asset_class="stock",
        start=warmup_start_s,
        end=cutoff_s,
        trading_days=all_trading_days,
        commission_rate=commission_rate,
    )


def _resolve_track2_calendar_bounds(
    lake_market: LakeMarketReader,
    start_date: date,
    cutoff: date,
) -> tuple[date, str]:
    cal_min, cal_max = lake_market.reference_store.calendar_bounds()
    warmup_start_d = _shift_days_clamped(start_date, -45)
    if cal_min is not None and warmup_start_d < cal_min:
        warmup_start_d = cal_min
    warmup_start_d = min(warmup_start_d, start_date)
    calendar_end_d = _shift_days_clamped(cutoff, _CALENDAR_BUFFER_DAYS)
    if cal_max is not None and calendar_end_d > cal_max:
        calendar_end_d = cal_max
    return warmup_start_d, max(calendar_end_d, cutoff).isoformat()


def _build_track2_participation_frame(
    *,
    roster_rows: Sequence[InstrumentMasterRow],
    window_dates: Sequence[str],
    scores_by_date: Mapping[str, Mapping[int, float]],
    warmup_days: int,
) -> pl.DataFrame:
    roster_df = pl.DataFrame(
        {
            "instrument_id": [int(r.instrument_id) for r in roster_rows],
            "symbol": [f"{r.ticker}.{r.exchange}" for r in roster_rows],
        },
        schema={"instrument_id": pl.Int64, "symbol": pl.String},
    )
    days_df = pl.DataFrame(
        {"trade_date": list(window_dates)},
        schema={"trade_date": pl.String},
    )
    win_set = set(window_dates)
    scored_pairs = [
        (day_s, int(iid))
        for day_s, day_scores in scores_by_date.items()
        if day_s in win_set
        for iid in day_scores
    ]
    scored_df = pl.DataFrame(
        scored_pairs,
        schema={"trade_date": pl.String, "instrument_id": pl.Int64},
        orient="row",
    ).with_columns(pl.lit(True).alias("__scored__"))
    return (
        roster_df.join(days_df, how="cross")
        .join(scored_df, on=["trade_date", "instrument_id"], how="left")
        .select(
            "instrument_id",
            "symbol",
            "trade_date",
            pl.when(pl.col("__scored__").fill_null(False))
            .then(pl.lit("eligible"))
            .otherwise(pl.lit("excluded"))
            .alias("status"),
            pl.col("__scored__").fill_null(False).alias("requires_quote"),
            pl.lit(True).alias("execution_available"),
            pl.lit(warmup_days, dtype=pl.Int64).alias("warmup_available"),
            pl.lit(warmup_days, dtype=pl.Int64).alias("warmup_required"),
        )
    )


def _build_track2_env(
    *,
    spec: StrategySpec,
    start_date: date,
    cutoff: date,
    clock: QueryClock,
    initial_cash: float,
    lake_market: LakeMarketReader,
    cost_config: CostConfig | None = None,
    paid_rights_bundle: tuple[tuple[PaidRightsTerms, ...], PaidRightsPolicy]
    | None = None,
    participation_scores: Mapping[str, Mapping[int, float]] | None = None,
) -> _Track2Env:
    asset_class: Literal["stock", "etf"] = (
        "etf" if spec.universe.asset_class == "etf" else "stock"
    )
    roster_rows, stock_ids, etf_ids = _resolve_track2_roster(
        spec=spec,
        asset_class=asset_class,
        start_date=start_date,
        cutoff=cutoff,
        lake_market=lake_market,
    )
    tickers = tuple(row.ts_code for row in roster_rows)
    id_map = {row.ts_code: InstrumentId(row.instrument_id) for row in roster_rows}
    display_map = {
        InstrumentId(row.instrument_id): f"{row.ticker}.{row.exchange}"
        for row in roster_rows
    }
    warmup_start_d, calendar_end_s = _resolve_track2_calendar_bounds(
        lake_market, start_date, cutoff
    )
    warmup_start_s, start_s, cutoff_s = (
        warmup_start_d.isoformat(),
        start_date.isoformat(),
        cutoff.isoformat(),
    )

    cand_bench_id, cand_bench_ticker = resolve_lake_benchmark(lake_market, "000300.SH")
    bench_id: InstrumentId | None = None
    bench_ticker: str | None = None
    if cand_bench_id is not None and cand_bench_ticker is not None:
        bench_bars = lake_market.lake_query.query(
            "idx_bar_daily",
            clock=clock,
            start_date=start_date,
            end_date=cutoff,
            instrument_ids=[int(cand_bench_id)],
        )
        if not bench_bars.is_empty():
            bench_id = cand_bench_id
            bench_ticker = cand_bench_ticker

    provider = _StrategyLakeProvider(
        lake_market=lake_market,
        asset_class=asset_class,
        clock=clock,
        id_map=id_map,
        benchmark_ticker=bench_ticker,
        benchmark_id=bench_id,
        default_adj=AdjType.NONE,
    )
    if etf_ids:
        provider.bind_etf_instruments(etf_ids)
    if stock_ids:
        stock_status = load_lake_stock_status(
            lake_market,
            clock=clock,
            start=warmup_start_d,
            end=cutoff,
            instrument_ids=stock_ids,
        )
        if stock_status is not None:
            provider.bind_stock_status(
                stock_status,
                roster_bounds={
                    row.instrument_id: (row.list_date, row.delist_date)
                    for row in roster_rows
                    if row.asset_class != "etf"
                },
            )

    all_trading_days = [
        str(d) for d in provider.get_schedule(warmup_start_s, cutoff_s)["trade_date"]
    ]
    window_dates = tuple(d for d in all_trading_days if start_s <= d <= cutoff_s)
    if not window_dates:
        raise AppCommandError(
            f"no open trading days in {start_s}..{cutoff_s} for {spec.strategy_id}"
        )

    ext_days = [
        str(d)
        for d in provider.get_schedule(warmup_start_s, calendar_end_s)["trade_date"]
    ]
    settlement_days = _extend_settlement_calendar(ext_days or all_trading_days, cutoff)
    next_session_map = {
        window_dates[i]: window_dates[i + 1] for i in range(len(window_dates) - 1)
    }
    eff_comm_rate = (
        cost_config.commission_rate
        if cost_config is not None
        else spec.execution.commission_rate
    )
    eff_price_mode: Literal["close", "next_open", "next_vwap"] = (
        cost_config.price_mode
        if (cost_config is not None and cost_config.price_mode is not None)
        else spec.execution.price_mode
    )
    eff_max_adv = (
        cost_config.max_adv_participation
        if (cost_config is not None and cost_config.max_adv_participation is not None)
        else spec.execution.max_adv_participation
    )
    eff_impact_y = (
        cost_config.impact_y
        if (cost_config is not None and cost_config.impact_y is not None)
        else spec.execution.impact_y
    )
    rule_provider = _build_track2_rule_provider(
        lake_market=lake_market,
        roster_rows=roster_rows,
        id_map=id_map,
        period=(warmup_start_s, cutoff_s),
        all_trading_days=all_trading_days,
        commission_rate=eff_comm_rate,
    )

    def _rules_getter(iid: InstrumentId, trade_date: str) -> InstrumentRules:
        rules = rule_provider.get_rules(trade_date, [iid])
        if iid not in rules:
            raise AppProcessError(f"missing instrument rule: {iid} {trade_date}")
        return rules[iid]

    is_etf = asset_class == "etf"
    raw_stamp = (
        cost_config.stamp_duty_rate
        if cost_config is not None
        else spec.execution.stamp_duty_rate
    )
    # Preserve AShareFeeModel's historical date-segmented stamp duty (0.10% pre
    # 2023-08-28 -> 0.05% post) and transfer fee when spec keeps modern defaults.
    custom_stamp = (
        0.0
        if is_etf
        else (
            None
            if cost_config is None and abs(raw_stamp - _DEFAULT_STAMP_DUTY) <= _ZERO_TOL
            else raw_stamp
        )
    )
    custom_transfer = (
        0.0
        if is_etf
        else (
            None
            if abs(spec.execution.transfer_fee_rate - _DEFAULT_TRANSFER_FEE)
            <= _ZERO_TOL
            else spec.execution.transfer_fee_rate
        )
    )
    eff_min_comm = (
        cost_config.commission_min
        if cost_config is not None
        else (_ETF_MIN_COMMISSION if is_etf else _STOCK_MIN_COMMISSION)
    )
    fee_model = OverrideFeeModel(
        _inner=AShareFeeModel(),
        _commission_rate=eff_comm_rate,
        _min_commission=eff_min_comm,
        _stamp_duty_rate=custom_stamp,
        _transfer_fee_rate=custom_transfer,
        _etf_instrument_ids=frozenset(etf_ids),
    )
    slippage_model = build_slippage_model(
        replace(
            cost_config,
            impact_y=eff_impact_y,
            max_adv_participation=eff_max_adv,
            price_mode=eff_price_mode,
        )
        if cost_config is not None
        else CostConfig(
            commission_rate=spec.execution.commission_rate,
            commission_min=_ETF_MIN_COMMISSION if is_etf else _STOCK_MIN_COMMISSION,
            stamp_duty_rate=0.0 if is_etf else spec.execution.stamp_duty_rate,
            slippage_bps=spec.execution.base_slippage_bps,
            impact_model=ImpactModel(spec.execution.impact_model),
            impact_y=spec.execution.impact_y,
            max_adv_participation=spec.execution.max_adv_participation,
            price_mode=spec.execution.price_mode,
        )
    )
    stock_divs = (
        load_lake_cash_dividends(
            lake_market,
            asset_class="stock",
            clock=clock,
            start=start_date,
            end=cutoff,
            instrument_ids=stock_ids,
        )
        if stock_ids
        else ()
    )
    etf_divs = (
        load_lake_cash_dividends(
            lake_market,
            asset_class="etf",
            clock=clock,
            start=start_date,
            end=cutoff,
            instrument_ids=etf_ids,
        )
        if etf_ids
        else ()
    )
    dividends = (*stock_divs, *etf_divs)
    conversions = (
        load_lake_etf_share_conversions(
            lake_market,
            clock=clock,
            start=start_date,
            end=cutoff,
            id_map=id_map,
        )[0]
        if etf_ids
        else ()
    )
    brokerage = BacktestBrokerage(
        account=Account(
            cash=CashBook(available=initial_cash, settled=initial_cash, frozen=0.0),
            floor_fractional_shares=True,
            dividends=dividends,
            conversions=conversions,
        ),
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=AShareFillModel(
                price_mode=eff_price_mode,
                max_adv_participation=eff_max_adv,
            ),
            fee_model=fee_model,
            slippage_model=slippage_model,
            settlement_model=AShareSettlementModel(trading_calendar=settlement_days),
        ),
        rules_getter=_rules_getter,
        paid_rights=paid_rights_bundle[0] if paid_rights_bundle else (),
        paid_rights_policy=(
            paid_rights_bundle[1]
            if paid_rights_bundle and paid_rights_bundle[0]
            else None
        ),
        record_execution_gaps=True,
    )
    participation_df = (
        _build_track2_participation_frame(
            roster_rows=roster_rows,
            window_dates=window_dates,
            scores_by_date=participation_scores,
            warmup_days=int(spec.universe.min_listing_days),
        )
        if participation_scores is not None
        else None
    )
    data_feed = ProviderBackedDataFeed(
        provider,
        tickers=tickers,
        start_date=warmup_start_s,
        end_date=cutoff_s,
        id_map=id_map,
        benchmark_id=bench_id,
        snapshot_providers=SnapshotProviders(
            require_source_snapshot_lineage=True,
            execution_calendar_end=calendar_end_s,
            participation=participation_df,
            report_only_benchmark_ticker=bench_ticker,
        ),
    )
    return _Track2Env(
        data_feed=data_feed,
        brokerage=brokerage,
        rule_provider=rule_provider,
        fee_model=fee_model,
        slippage_model=slippage_model,
        display_map=display_map,
        window_dates=window_dates,
        next_session_map=next_session_map,
        benchmark_id=bench_id,
    )


def _preregister_track2_run(
    *,
    backtest_services: BacktestServiceOptions,
    run_id: str,
    request: Track2RunRequest,
    cutoff_s: str,
    canonical_hex: str,
    param_hash: str,
) -> None:
    run_svc = backtest_services.run_service
    if run_svc is None:
        return
    if run_svc.get_run(run_id) is not None:
        return
    spec = request.spec
    config_json = json_dumps(
        {
            "start_date": request.start_date.isoformat(),
            "end_date": cutoff_s,
            "as_of_date": (
                request.as_of_date.isoformat()
                if request.as_of_date is not None
                else None
            ),
            "phase": request.phase,
            "initial_cash": request.initial_cash,
            "strategy_version": spec.version,
            "strategy_name": spec.name,
            "base_spec_hash": canonical_hex,
            "spec_hash": canonical_hex,
            "verified_spec_hash": spec.spec_hash,
            "strategy_spec_json": serialize_strategy_spec(spec),
            "parameter_hash": param_hash,
            "engine_track": "track2",
            "rebalance_freq": spec.allocation.rebalance_freq,
            "price_mode": (
                request.cost_config.price_mode
                if (
                    request.cost_config is not None
                    and request.cost_config.price_mode is not None
                )
                else spec.execution.price_mode
            ),
            "execution_delay": 1,
            "knowledge_lag_days": 0,
        }
    )
    run_svc.create_run(
        run_id=run_id,
        strategy_id=spec.strategy_id,
        strategy_version=str(spec.version),
        mode="backtest",
        parent_run_id=request.parent_run_id,
        config_json=config_json,
    )


type _PostMetrics = tuple[
    RuleTriggerSummary,
    VectorizedBacktestResult,
    int,
    DeflatedSharpeResult,
    bool,
    str,
]


def _make_post_metrics_evaluator(
    *,
    t0: float,
    request: Track2RunRequest,
    cutoff: date,
    counters: _StrategyRuleCounters,
    one_word_bars: frozenset[tuple[str, int]],
    dual_speed: DualSpeedBacktestService,
    prior_identical: bool,
) -> Callable[[BacktestReport, bool], _PostMetrics]:
    cached: dict[bool, _PostMetrics] = {}
    spec = request.spec

    def _evaluate(report: BacktestReport, record_trial: bool) -> _PostMetrics:
        if record_trial in cached:
            return cached[record_trial]
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        triggers = _aggregate_rule_triggers(
            report=report, counters=counters, one_word_bars=one_word_bars
        )
        vec_res = _report_to_vectorized_result(
            report=report,
            initial_cash=request.initial_cash,
            triggers=triggers,
            elapsed_ms=elapsed_ms,
        )
        trial_count, trial_samples, incremented, trial_note = (
            dual_speed.record_or_dedup_trial(
                strategy_family=spec.strategy_id,
                spec_fingerprint=spec.spec_hash,
                start_date=request.start_date,
                end_date=cutoff,
                sharpe=vec_res.sharpe,
                record=record_trial,
                already_persisted=prior_identical,
            )
        )
        dsr = compute_deflated_sharpe(
            vec_res.daily_returns,
            n_trials=trial_count,
            trial_sharpes=trial_samples,
        )
        result: _PostMetrics = (
            triggers,
            vec_res,
            trial_count,
            dsr,
            incremented,
            trial_note,
        )
        cached[record_trial] = result
        return result

    return _evaluate


def run_strategy_track2(
    request: Track2RunRequest,
    *,
    lake_market: LakeMarketReader,
    dual_speed: DualSpeedBacktestService,
    backtest_services: BacktestServiceOptions,
) -> Track2RunOutput:
    """Execute real Track 2 BacktestService for StrategySpec and persist artifacts."""
    t0 = time.perf_counter()
    spec = request.spec
    clock, cutoff = resolve_backtest_clock_cutoff(
        request.start_date,
        request.end_date,
        as_of_date=request.as_of_date,
        phase=request.phase,
    )

    causal = _build_causal_context(
        spec=spec,
        dual_speed=dual_speed,
        clock=clock,
        start_date=request.start_date,
        cutoff=cutoff,
    )
    record_participation = (
        backtest_services.artifact_service is not None
        and backtest_services.evidence_layout is not None
    )
    env = _build_track2_env(
        spec=spec,
        start_date=request.start_date,
        cutoff=cutoff,
        clock=clock,
        initial_cash=request.initial_cash,
        lake_market=lake_market,
        cost_config=request.cost_config,
        paid_rights_bundle=(
            (request.paid_rights, request.paid_rights_policy)
            if request.paid_rights
            else None
        ),
        participation_scores=(causal.scores_by_date if record_participation else None),
    )

    run_id = request.run_id or f"v3-{uuid.uuid4().hex[:8]}"
    canonical_hex = canonical_spec_hex64(spec.spec_hash)
    param_hash = canonical_parameter_hash(())
    prior_identical = _has_prior_identical_run(
        backtest_services.run_service,
        strategy_id=spec.strategy_id,
        spec_hash=spec.spec_hash,
        start_date=request.start_date,
        end_date=cutoff,
        exclude_run_id=run_id,
    )
    _preregister_track2_run(
        backtest_services=backtest_services,
        run_id=run_id,
        request=request,
        cutoff_s=cutoff.isoformat(),
        canonical_hex=canonical_hex,
        param_hash=param_hash,
    )

    counters = _StrategyRuleCounters()
    bundle_planner = _StrategyBundlePlanner(
        spec=spec,
        run_id=run_id,
        window_dates=env.window_dates,
        next_session_map=env.next_session_map,
        causal=causal,
        counters=counters,
    )
    compute_post = _make_post_metrics_evaluator(
        t0=t0,
        request=request,
        cutoff=cutoff,
        counters=counters,
        one_word_bars=causal.one_word_bars,
        dual_speed=dual_speed,
        prior_identical=prior_identical,
    )
    service_ref: list[BacktestService] = []

    def _extra_report_fields(report: BacktestReport) -> dict[str, object]:
        is_completed = bool(
            service_ref and service_ref[0].last_terminal_status == "completed"
        )
        triggers, _, trial_count, dsr, incremented, trial_note = compute_post(
            report, is_completed
        )
        return {
            "engine_track": "track2",
            "rebalance_freq": spec.allocation.rebalance_freq,
            "verified_spec_hash": spec.spec_hash,
            "rule_triggers": triggers.to_dict(),
            "trial_count": trial_count,
            "dsr": dsr.deflated_sharpe_prob,
            "trial_incremented": incremented,
            "trial_note": trial_note,
        }

    eff_price_mode: Literal["close", "next_open", "next_vwap"] = (
        request.cost_config.price_mode
        if (
            request.cost_config is not None
            and request.cost_config.price_mode is not None
        )
        else spec.execution.price_mode
    )
    eff_max_adv = (
        request.cost_config.max_adv_participation
        if (
            request.cost_config is not None
            and request.cost_config.max_adv_participation is not None
        )
        else spec.execution.max_adv_participation
    )
    service_cfg = BacktestServiceConfig(
        strategy_id=spec.strategy_id,
        strategy_version=str(spec.version),
        run_id=run_id,
        parent_run_id=request.parent_run_id,
        code_version=request.code_version,
        start_date=request.start_date.isoformat(),
        end_date=cutoff.isoformat(),
        initial_cash=request.initial_cash,
        benchmark_id=env.benchmark_id,
        rebalance_freq="daily",
        execution_delay=1,
        knowledge_lag_days=0,
        price_mode=eff_price_mode,
        max_adv_participation=eff_max_adv,
        spec_hash=canonical_hex,
        base_spec_hash=canonical_hex,
        parameter_hash=param_hash,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
    )
    service_opts = replace(
        backtest_services,
        fee_model=env.fee_model,
        slippage_model=env.slippage_model,
        rule_provider=env.rule_provider,
        display_map=env.display_map,
        input_bundle_builder=bundle_planner,
        extra_report_fields_factory=_extra_report_fields,
        report_request_hash=(
            request.report_request_hash or backtest_services.report_request_hash
        ),
        replay_frozen_inputs=(
            request.replay_frozen_inputs or backtest_services.replay_frozen_inputs
        ),
    )
    pre_trade_checks: list[PreTradeRiskCheck] = [
        PriceValidityCheck(),
        LotSizeCheck(),
        NoShortSellCheck(),
        BuyingPowerCheck(),
    ]
    if spec.allocation.max_industry_weight is not None:
        pre_trade_checks.append(
            IndustryConcentrationPreCheck(
                max_industry_weight=spec.allocation.max_industry_weight
            )
        )
    service = BacktestService(
        config=service_cfg,
        pipeline=StrategyPipeline(stages=[_PassThroughWeightStage()]),
        planner=SimpleExecutionPlanner(),
        brokerage=env.brokerage,
        pre_trade_check=CompositePreTradeCheck(checks=tuple(pre_trade_checks)),
        data_feed=env.data_feed,
        options=service_opts,
    )
    service_ref.append(service)
    report = service.run()

    triggers, vec_res, trial_count, dsr, incremented, trial_note = compute_post(
        report, service.last_terminal_status == "completed"
    )
    tearsheet = build_tearsheet_analytics(
        report.nav_series,
        initial_cash=request.initial_cash,
    )
    screen_out = FastScreenOutput(
        result=vec_res,
        tearsheet=tearsheet,
        dsr=dsr,
        trial_count=trial_count,
        strategy_family=spec.strategy_id,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        trial_incremented=incremented,
        trial_note=trial_note,
    )
    return Track2RunOutput(
        run_id=run_id,
        engine_track="track2",
        verified_spec_hash=spec.spec_hash,
        screen=screen_out,
        rule_triggers=triggers,
        total_trades=len(report.fill_log),
        final_nav=report.final_nav,
    )


def run_strategy_track2_isolated(
    request: Track2RunRequest,
    *,
    lake_market: LakeMarketReader,
    dual_speed: DualSpeedBacktestService,
) -> BacktestReport:
    """Run an isolated in-memory Track 2 backtest with ZERO DB/artifact/trial writes."""
    spec = request.spec
    effective_as_of = request.as_of_date or request.end_date
    cutoff = min(request.end_date, effective_as_of)
    if cutoff < request.start_date:
        raise AppCommandError("as_of_date/end_date cannot precede start_date")
    clock = QueryClock.post_close(effective_as_of)

    causal = _build_causal_context(
        spec=spec,
        dual_speed=dual_speed,
        clock=clock,
        start_date=request.start_date,
        cutoff=cutoff,
    )
    env = _build_track2_env(
        spec=spec,
        start_date=request.start_date,
        cutoff=cutoff,
        clock=clock,
        initial_cash=request.initial_cash,
        lake_market=lake_market,
        paid_rights_bundle=(
            (request.paid_rights, request.paid_rights_policy)
            if request.paid_rights
            else None
        ),
    )

    run_id = f"drift-iso-{uuid.uuid4().hex[:8]}"
    canonical_hex = canonical_spec_hex64(spec.spec_hash)
    param_hash = canonical_parameter_hash(())
    counters = _StrategyRuleCounters()
    bundle_planner = _StrategyBundlePlanner(
        spec=spec,
        run_id=run_id,
        window_dates=env.window_dates,
        next_session_map=env.next_session_map,
        causal=causal,
        counters=counters,
    )
    service_cfg = BacktestServiceConfig(
        strategy_id=spec.strategy_id,
        strategy_version=str(spec.version),
        run_id=run_id,
        start_date=request.start_date.isoformat(),
        end_date=cutoff.isoformat(),
        initial_cash=request.initial_cash,
        rebalance_freq="daily",
        execution_delay=1,
        knowledge_lag_days=0,
        price_mode=spec.execution.price_mode,
        max_adv_participation=spec.execution.max_adv_participation,
        spec_hash=canonical_hex,
        base_spec_hash=canonical_hex,
        parameter_hash=param_hash,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
    )
    service_opts = BacktestServiceOptions(
        fee_model=env.fee_model,
        slippage_model=env.slippage_model,
        rule_provider=env.rule_provider,
        display_map=env.display_map,
        input_bundle_builder=bundle_planner,
    )
    pre_trade_checks: list[PreTradeRiskCheck] = [
        PriceValidityCheck(),
        LotSizeCheck(),
        NoShortSellCheck(),
        BuyingPowerCheck(),
    ]
    if spec.allocation.max_industry_weight is not None:
        pre_trade_checks.append(
            IndustryConcentrationPreCheck(
                max_industry_weight=spec.allocation.max_industry_weight
            )
        )
    service = BacktestService(
        config=service_cfg,
        pipeline=StrategyPipeline(stages=[_PassThroughWeightStage()]),
        planner=SimpleExecutionPlanner(),
        brokerage=env.brokerage,
        pre_trade_check=CompositePreTradeCheck(checks=tuple(pre_trade_checks)),
        data_feed=env.data_feed,
        options=service_opts,
    )
    return service.run()


_HALT_LIMIT_HINTS: tuple[str, ...] = (
    "suspend",
    "halt",
    "limit",
    "one_word",
    "停牌",
    "涨停",
    "跌停",
    "一字板",
)


@dataclass(frozen=True, slots=True)
class Track2IsolatedSnapshotRequest:
    """Parameters for an isolated same-window Track 2 drift verification run."""

    strategy_id: str
    start_date: date
    end_date: date
    initial_cash: float
    version: int | None = None
    spec_hash: str | None = None


def _try_store_call(
    store: object,
    method: str,
    *args: object,
    **kwargs: object,
) -> StrategySpec | None:
    fn = getattr(store, method, None)
    if not callable(fn):
        return None
    res = fn(*args, **kwargs)
    return res if isinstance(res, StrategySpec) else None


def _resolve_strategy_spec_for_snapshot(
    strategy_store: object,
    *,
    strategy_id: str,
    version: int | None,
    spec_hash: str | None,
) -> StrategySpec:
    if spec_hash is not None and spec_hash.strip():
        found = _try_store_call(
            strategy_store, "get_by_spec_hash", strategy_id, spec_hash.strip()
        )
        if found is not None:
            return found
    if version is not None:
        found = _try_store_call(
            strategy_store, "get_version", strategy_id, version
        ) or _try_store_call(strategy_store, "get", strategy_id, version=version)
        if found is not None:
            return found
    found = _try_store_call(strategy_store, "get_active", strategy_id)
    if found is not None:
        return found
    if not callable(getattr(strategy_store, "get", None)):
        raise AppCommandError("strategy_store does not expose get()")
    found = _try_store_call(strategy_store, "get", strategy_id)
    if found is None:
        raise AppCommandError(f"strategy v3 not found: {strategy_id}")
    return found


def run_strategy_v3_track2_isolated_snapshot(
    request: Track2IsolatedSnapshotRequest,
    *,
    strategy_store: object,
    lake_market: LakeMarketReader,
    dual_speed: DualSpeedBacktestService,
) -> IsolatedTrack2Snapshot:
    """Load exact historical/active StrategySpec and execute isolated Track 2."""
    spec = _resolve_strategy_spec_for_snapshot(
        strategy_store,
        strategy_id=request.strategy_id,
        version=request.version,
        spec_hash=request.spec_hash,
    )
    report = run_strategy_track2_isolated(
        Track2RunRequest(
            spec=spec,
            start_date=request.start_date,
            end_date=request.end_date,
            as_of_date=request.end_date,
            initial_cash=request.initial_cash,
        ),
        lake_market=lake_market,
        dual_speed=dual_speed,
    )
    inst_codes = lake_market.reference_store.get_ts_codes_by_ids(
        {int(f.instrument_id) for f in report.fill_log}
        | {int(g.instrument_id) for g in (report.order_execution_gaps or ())}
    )
    fills = tuple(
        DriftTradeFill(
            trade_date=f.event_time.date(),
            instrument_id=int(f.instrument_id),
            ts_code=inst_codes.get(int(f.instrument_id), f"{int(f.instrument_id):06d}"),
            side="sell" if f.direction.value.lower() == "sell" else "buy",
            quantity=float(f.filled_quantity),
            price=float(f.fill_price),
            fees=float(f.fee),
        )
        for f in report.fill_log
    )
    blocked = tuple(
        DriftBlockedOrder(
            trade_date=date.fromisoformat(g.trade_date[:10]),
            instrument_id=int(g.instrument_id),
            ts_code=inst_codes.get(int(g.instrument_id), f"{int(g.instrument_id):06d}"),
            side="sell" if (g.side or "").lower() == "sell" else "buy",
            target_quantity=(
                float(g.target_quantity) if g.target_quantity is not None else 0.0
            ),
            reason=g.reason,
            is_halt_or_limit=any(k in g.reason.lower() for k in _HALT_LIMIT_HINTS),
        )
        for g in (report.order_execution_gaps or ())
    )
    return IsolatedTrack2Snapshot(
        run_id=report.run_id,
        nav_series=report.nav_series,
        fills=fills,
        blocked_orders=blocked,
    )
