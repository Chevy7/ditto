"""
Zero-DI Python / Jupyter Research SDK for Ditto Data Lake v2.

Allows quantitative researchers working in Jupyter, Marimo, or standalone Python
scripts to pull strictly PIT-safe Polars panels, train external ML models
(LightGBM / PyTorch / CatBoost outside Ditto's runtime), register external
alpha signals, evaluate factors through Ditto's institutional Factor Lab, and
run realistic Track 2 A-share/ETF backtests without any Dishka DI boilerplate.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_backtest.joint_portfolio_netting import (
    JointCashBacktestConfig,
    JointCashBacktestResult,
    simulate_joint_cash_multi_strategy,
)
from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    screen_double_low_convertible_bonds,
)
from ditto_backtest.statistics import BacktestReport
from ditto_data.catalog.lake_catalog_store import (
    LakeCatalogStore,
    lake_catalog_migrations,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import (
    ReferenceStore,
    reference_store_migrations,
)
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.custom_factors import (
    CustomFactorInput,
    CustomFactorRow,
    CustomFactorStorePort,
    ExternalAlphaSignalRow,
    ExternalAlphaSignalStorePort,
)
from ditto_features.di.storage import (
    open_custom_factor_store,
    open_external_alpha_signal_store,
)
from ditto_features.errors import FactorValidationError
from ditto_features.panel.external_signals import (
    EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV,
    ExternalSignalRegistryService,
    resolve_external_signal_allowed_dirs,
)
from ditto_features.panel.panel_builder import (
    AssetClass,
    FactorPanelBuilder,
    PanelAssetClass,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import (
    FactorEvaluationOutput,
    FactorEvaluationRequest,
    FactorLabService,
    NeutralizationMode,
    PreprocessConfig,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import (
    validate_sqlite_schema_version_for_open,
    validate_sqlite_version_bounds,
)
from ditto_strategy.di.storage import (
    open_strategy_trial_counter_store,
)
from ditto_strategy.specs.models import StrategySpec

from ditto_application.contracts.core import CostConfig
from ditto_application.exceptions import AppValidationError
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.maintenance.macos_deploy import (
    BASELINE_WORKSTATION_VERSION,
    TARGET_WORKSTATION_VERSION,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2RunRequest,
    run_strategy_track2_isolated,
)

__all__ = [
    "ResearchWorkspace",
    "SdkFactorEvalOptions",
    "SdkPanelOptions",
    "backtest_track2",
    "evaluate_factor",
    "export_parquet",
    "load_panel",
    "open_research_workspace",
    "register_external_signal",
]


_SDK_WORKSTATION_BOOTSTRAP_TABLES: frozenset[str] = frozenset(
    {
        "custom_factor",
        "external_alpha_signal",
        "strategy_trial_counter",
        "strategy_trial_dedup",
    }
)


def _parse_date(value: date | str) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class SdkPanelOptions:
    """Optional parameters for ``ResearchWorkspace.load_panel``."""

    asset_class: PanelAssetClass = "stock"
    dependencies: tuple[str, ...] = ()
    as_of_date: date | str | None = None
    instrument_ids: tuple[int, ...] | None = None
    lookback_days: int = 0
    include_quarantined: bool = False


@dataclass(frozen=True, slots=True)
class SdkFactorEvalOptions:
    """Optional parameters for ``ResearchWorkspace.evaluate_factor``."""

    asset_class: AssetClass = "stock"
    as_of_date: date | str | None = None
    instrument_ids: tuple[int, ...] | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    neutralization_mode: NeutralizationMode = "none"
    cost_bps_one_way: float = 15.0
    top_k: int = 20
    mask: TradableMaskConfig | None = None


class ResearchWorkspace:
    """Self-contained zero-DI research facade bound to a Ditto data root."""

    def __init__(
        self,
        data_root: str | Path,
        *,
        state_root: str | Path | None = None,
        read_only: bool = True,
    ) -> None:
        resolved_data = Path(data_root).expanduser().resolve(strict=False)
        resolved_state = (
            Path(state_root).expanduser().resolve(strict=False)
            if state_root is not None
            else resolved_data
        )
        self._data_root = resolved_data
        self._lake_root = resolved_data / "lake"
        self._state_root = resolved_state
        self._read_only = read_only
        self._external_signals_dir = resolved_state / "external_signals"
        ws_db = self._state_root / "workstation" / "workstation.sqlite"
        if ws_db.is_file():
            validate_sqlite_version_bounds(
                ws_db,
                baseline_version=BASELINE_WORKSTATION_VERSION,
                target_version=TARGET_WORKSTATION_VERSION,
                mode="read_only" if read_only else "writer_no_migrate",
                allowed_v0_tables=(
                    frozenset() if read_only else _SDK_WORKSTATION_BOOTSTRAP_TABLES
                ),
            )
        if not read_only:
            ref_db = self._state_root / "reference" / "reference.sqlite"
            if ref_db.is_file():
                validate_sqlite_schema_version_for_open(
                    ref_db, reference_store_migrations()
                )
            cat_db = self._state_root / "catalog" / "lake_catalog.sqlite"
            if cat_db.is_file():
                validate_sqlite_schema_version_for_open(
                    cat_db, lake_catalog_migrations()
                )
        self._reference_store = ReferenceStore(self._state_root, read_only=read_only)
        self._catalog_store = LakeCatalogStore(self._state_root, read_only=read_only)
        self._custom_factor_store: CustomFactorStorePort = open_custom_factor_store(
            ws_db, read_only=read_only
        )
        self._external_signal_store: ExternalAlphaSignalStorePort = (
            open_external_alpha_signal_store(ws_db, read_only=read_only)
        )
        self._trial_counter_store = open_strategy_trial_counter_store(
            ws_db, read_only=read_only
        )
        self._reader = LakePartitionReader(self._lake_root)
        self._cache = LakeHotCache(
            reader=self._reader,
            catalog_store=self._catalog_store,
        )
        self._lake_query = LakeQueryService(
            cache=self._cache,
            reference_store=self._reference_store,
        )
        allowed_signal_dirs = resolve_external_signal_allowed_dirs(
            state_root=self._state_root,
            extra_dirs_env_value=os.environ.get(EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV),
            path_sep=os.pathsep,
        )
        self._panel_builder = FactorPanelBuilder(
            lake_query=self._lake_query,
            reference_store=self._reference_store,
            catalog_store=self._catalog_store,
            external_signal_store=self._external_signal_store,
            external_signal_allowed_dirs=allowed_signal_dirs,
        )
        self._factor_lab = FactorLabService(
            panel_builder=self._panel_builder,
            custom_factor_store=self._custom_factor_store,
            external_signal_store=self._external_signal_store,
            external_signal_allowed_dirs=allowed_signal_dirs,
        )
        self._external_signals = ExternalSignalRegistryService(
            self._external_signal_store,
            allowed_dirs=allowed_signal_dirs,
        )
        self._lake_market = LakeMarketReader(
            lake_query=self._lake_query,
            reference_store=self._reference_store,
            catalog_store=self._catalog_store,
        )

    @property
    def read_only(self) -> bool:
        """Return whether this workspace enforces strict SQLite read-only mode."""
        return self._read_only

    def _require_writable(self, action: str) -> None:
        if self._read_only:
            raise AppValidationError(
                f"Cannot {action}: research client is open in read-only mode "
                "(reopen with read_only=False to persist changes)",
                error_code="RESEARCH_READ_ONLY",
            )

    @property
    def data_root(self) -> Path:
        """Return resolved Ditto data root directory."""
        return self._data_root

    @property
    def state_root(self) -> Path:
        """Return resolved Ditto state root directory."""
        return self._state_root

    @property
    def reference_store(self) -> ReferenceStore:
        """Return the RPO=0 ``reference.sqlite`` store."""
        return self._reference_store

    @property
    def catalog_store(self) -> LakeCatalogStore:
        """Return the rebuildable ``lake_catalog.sqlite`` store."""
        return self._catalog_store

    @property
    def custom_factor_store(self) -> CustomFactorStorePort:
        """Return the RPO=0 ``custom_factors`` store."""
        return self._custom_factor_store

    @property
    def external_signal_store(self) -> ExternalAlphaSignalStorePort:
        """Return the RPO=0 ``external_alpha_signals`` store."""
        return self._external_signal_store

    def load_panel(
        self,
        *,
        start_date: date | str,
        end_date: date | str,
        dependencies: Sequence[str] = (),
        as_of_date: date | str | None = None,
        options: SdkPanelOptions | None = None,
    ) -> pl.DataFrame:
        """Load a strictly PIT-enforced Polars wide panel from Lake v2."""
        opts = options if options is not None else SdkPanelOptions()
        start = _parse_date(start_date)
        end = _parse_date(end_date)
        raw_as_of = as_of_date if as_of_date is not None else opts.as_of_date
        cutoff = _parse_date(raw_as_of) if raw_as_of is not None else end
        merged_deps = tuple(dict.fromkeys((*opts.dependencies, *dependencies)))
        return self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=QueryClock.post_close(cutoff),
                start_date=start,
                end_date=end,
                asset_class=opts.asset_class,
                dependencies=merged_deps,
                lookback_days=max(0, int(opts.lookback_days)),
                instrument_ids=opts.instrument_ids,
                include_quarantined=opts.include_quarantined,
            )
        )

    def evaluate_factor(
        self,
        expression: str,
        *,
        start_date: date | str,
        end_date: date | str,
        options: SdkFactorEvalOptions | None = None,
    ) -> FactorEvaluationOutput:
        """Compile and evaluate a factor expression (including ext.* signals)."""
        opts = options if options is not None else SdkFactorEvalOptions()
        start = _parse_date(start_date)
        end = _parse_date(end_date)
        cutoff = _parse_date(opts.as_of_date) if opts.as_of_date is not None else end
        return self._factor_lab.evaluate(
            FactorEvaluationRequest(
                expression=expression,
                clock=QueryClock.post_close(cutoff),
                start_date=start,
                end_date=end,
                asset_class=opts.asset_class,
                instrument_ids=opts.instrument_ids,
                mask=opts.mask if opts.mask is not None else TradableMaskConfig(),
                preprocess=PreprocessConfig(
                    neutralization_mode=opts.neutralization_mode,
                    neutralize_industry_size=(
                        opts.neutralization_mode == "industry_size"
                    ),
                ),
                holding_period=opts.holding_period,
                n_quantiles=opts.n_quantiles,
                cost_bps_one_way=opts.cost_bps_one_way,
                top_k=opts.top_k,
            )
        )

    def backtest_track2(
        self,
        spec: StrategySpec,
        *,
        start_date: date | str,
        end_date: date | str,
        as_of_date: date | str | None = None,
        initial_cash: float = 1_000_000.0,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        cost_config: CostConfig | None = None,
    ) -> BacktestReport:
        """Execute an isolated, realistic Track 2 A-share/ETF backtest."""
        start = _parse_date(start_date)
        end = _parse_date(end_date)
        parsed_as_of = _parse_date(as_of_date) if as_of_date is not None else None
        dual_speed = DualSpeedBacktestService(
            panel_builder=self._panel_builder,
            trial_counter_store=(
                None if self._read_only else self._trial_counter_store
            ),
            state_root=self._state_root,
        )
        return run_strategy_track2_isolated(
            Track2RunRequest(
                spec=spec,
                start_date=start,
                end_date=end,
                as_of_date=parsed_as_of,
                initial_cash=initial_cash,
                phase=phase,
                cost_config=cost_config,
            ),
            lake_market=self._lake_market,
            dual_speed=dual_speed,
        )

    def register_external_signal(
        self,
        signal_name: str,
        source: pl.DataFrame | str | Path,
        *,
        asset_class: Literal["stock", "etf"] = "stock",
        description: str = "",
        output_path: str | Path | None = None,
    ) -> ExternalAlphaSignalRow:
        """Validate and register an external ML/custom alpha signal table."""
        self._require_writable("register external signal")
        try:
            if isinstance(source, pl.DataFrame):
                target = (
                    Path(output_path)
                    if output_path is not None
                    else self._external_signals_dir / f"{signal_name.strip()}.parquet"
                )
                return self._external_signals.register_frame(
                    signal_name=signal_name,
                    frame=source,
                    output_path=target,
                    asset_class=asset_class,
                    description=description,
                )
            return self._external_signals.register_file(
                signal_name=signal_name,
                file_path=source,
                asset_class=asset_class,
                description=description,
            )
        except FactorValidationError as exc:
            raise AppValidationError(
                str(exc),
                error_code=exc.error_code,
                details=dict(exc.details) if exc.details else None,
            ) from exc

    def list_external_signals(self) -> tuple[ExternalAlphaSignalRow, ...]:
        """List registered external alpha signals."""
        return self._factor_lab.list_external_signals()

    def save_custom_factor(self, entry: CustomFactorInput) -> CustomFactorRow:
        """Persist a validated custom factor expression into workstation.sqlite."""
        self._require_writable("save custom factor")
        try:
            return self._factor_lab.upsert_custom_factor(entry)
        except FactorValidationError as exc:
            raise AppValidationError(
                str(exc),
                error_code=exc.error_code,
                details=dict(exc.details) if exc.details else None,
            ) from exc

    def list_custom_factors(
        self,
        *,
        asset_class: AssetClass | None = None,
    ) -> tuple[CustomFactorRow, ...]:
        """List saved custom factors from workstation.sqlite."""
        return self._factor_lab.list_custom_factors(asset_class=asset_class)

    def simulate_joint_portfolio(
        self,
        *,
        dates: Sequence[str],
        member_weights: dict[str, float],
        sleeve_targets_by_date: dict[str, dict[str, dict[int, float]]],
        prices_by_date: dict[str, dict[int, float]],
        config: JointCashBacktestConfig | None = None,
        futures_bars: dict[str, FuturesBarPoint] | None = None,
    ) -> JointCashBacktestResult:
        """Run true joint-cash multi-strategy netting simulation from Python/Jupyter."""
        return simulate_joint_cash_multi_strategy(
            dates=dates,
            member_weights=member_weights,
            sleeve_targets_by_date=sleeve_targets_by_date,
            prices_by_date=prices_by_date,
            config=config,
            futures_bars=futures_bars,
        )

    def screen_convertible_bonds(
        self,
        cb_frame: pl.DataFrame,
        *,
        as_of_date: date | str,
        top_k: int = 20,
        max_double_low: float | None = 135.0,
        exclude_call_risk: bool = True,
    ) -> pl.DataFrame:
        """PIT-safe convertible bond double-low & call-trigger screener."""
        return screen_double_low_convertible_bonds(
            cb_frame,
            as_of_date=_parse_date(as_of_date),
            top_k=top_k,
            max_double_low=max_double_low,
            exclude_call_risk=exclude_call_risk,
        )


def open_research_workspace(
    data_root: str | Path,
    *,
    state_root: str | Path | None = None,
    read_only: bool = True,
) -> ResearchWorkspace:
    """Open a zero-DI Ditto research workspace bound to ``data_root``."""
    return ResearchWorkspace(data_root, state_root=state_root, read_only=read_only)


def export_parquet(frame: pl.DataFrame, path: str | Path) -> Path:
    """Atomically export any Polars DataFrame to a Parquet file."""
    target = Path(path).expanduser().resolve(strict=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    frame.write_parquet(tmp)
    tmp.replace(target)
    return target


def load_panel(
    data_root: str | Path,
    *,
    start_date: date | str,
    end_date: date | str,
    dependencies: Sequence[str] = (),
    as_of_date: date | str | None = None,
    options: SdkPanelOptions | None = None,
) -> pl.DataFrame:
    """Convenience wrapper: open workspace and load a PIT-safe Polars panel."""
    return open_research_workspace(data_root).load_panel(
        start_date=start_date,
        end_date=end_date,
        dependencies=dependencies,
        as_of_date=as_of_date,
        options=options,
    )


def evaluate_factor(
    data_root: str | Path,
    expression: str,
    *,
    start_date: date | str,
    end_date: date | str,
    options: SdkFactorEvalOptions | None = None,
) -> FactorEvaluationOutput:
    """Convenience wrapper: evaluate a factor DSL expression over Lake v2."""
    return open_research_workspace(data_root).evaluate_factor(
        expression,
        start_date=start_date,
        end_date=end_date,
        options=options,
    )


def backtest_track2(
    data_root: str | Path,
    spec: StrategySpec,
    *,
    start_date: date | str,
    end_date: date | str,
    as_of_date: date | str | None = None,
    initial_cash: float = 1_000_000.0,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    cost_config: CostConfig | None = None,
) -> BacktestReport:
    """Convenience wrapper: execute an isolated Track 2 backtest over Lake v2."""
    return open_research_workspace(data_root).backtest_track2(
        spec,
        start_date=start_date,
        end_date=end_date,
        as_of_date=as_of_date,
        initial_cash=initial_cash,
        phase=phase,
        cost_config=cost_config,
    )


def register_external_signal(
    data_root: str | Path,
    signal_name: str,
    source: pl.DataFrame | str | Path,
    *,
    asset_class: Literal["stock", "etf"] = "stock",
    description: str = "",
    output_path: str | Path | None = None,
) -> ExternalAlphaSignalRow:
    """Convenience wrapper: register a PIT-validated external alpha signal."""
    return open_research_workspace(data_root, read_only=False).register_external_signal(
        signal_name,
        source,
        asset_class=asset_class,
        description=description,
        output_path=output_path,
    )
