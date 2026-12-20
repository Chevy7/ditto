"""App-layer factor evaluation facade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

import polars as pl
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_features.errors import DerivedError, DerivedNotFoundError
from ditto_features.evaluation.evaluator import (
    EvaluationConfig,
    FactorEvaluator,
)
from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.report import FactorEvaluationReport
from ditto_features.evaluation.sample import GrossForwardReturns, QuantileForwardReturns
from ditto_features.evaluation.series import (
    DEFAULT_ROLLING_IR_WINDOW,
    FactorEvaluationSeries,
)
from ditto_features.materialization.time_evidence import requires_membership_evidence
from ditto_features.services import DerivedArtifactReader

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.forward_return_service import (
    ForwardReturnOptions,
    ForwardReturnService,
)
from ditto_application.research_dataset_inputs import parse_lake_version_id

__all__ = [
    "EvaluationOptions",
    "FactorEvaluationFacade",
    "validate_evaluation_input",
]


@dataclass(frozen=True)
class EvaluationOptions:
    """评估配置参数."""

    start: str | None = None
    end: str | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    asset_class: str | None = "stock"
    adj: str = "none"
    run_regime_ic: bool = False
    run_performance_attribution: bool = False
    dataset_id: str = ""
    catalog_snapshot_id: str = ""
    universe: str = ""
    cost_bps: float = 0.0


_DEFAULT_OPTIONS = EvaluationOptions()


class FactorEvaluationFacade:
    """
    App-layer entry point for factor evaluation over Lake v2.

    Coordinates artifact loading via :class:`DerivedArtifactReader`,
    forward-return computation via :class:`ForwardReturnService`, and
    metric aggregation via :class:`FactorEvaluator`.
    """

    def __init__(
        self,
        *,
        artifact_reader: DerivedArtifactReader,
        lake_market: LakeMarketReader,
    ) -> None:
        self._artifact_reader = artifact_reader
        self._lake_market = lake_market

    def evaluate(
        self,
        factor_id: str,
        version: int | None = None,
        *,
        options: EvaluationOptions = _DEFAULT_OPTIONS,
    ) -> FactorEvaluationReport:
        """评估单个因子并返回完整报告."""
        resolved_version = self._resolve_version(factor_id, version)

        factor_df, forward_returns, identity = self._read_factor_frame(
            factor_id,
            resolved_version,
            options=options,
        )

        evaluator = FactorEvaluator(
            forward_return_provider=forward_returns,
        )
        config = EvaluationConfig(
            asset_class=options.asset_class or forward_returns.asset_class,
            adj=options.adj,
            holding_period=options.holding_period,
            cost_bps=options.cost_bps,
            n_quantiles=options.n_quantiles,
            run_regime_ic=options.run_regime_ic,
            run_performance_attribution=options.run_performance_attribution,
        )
        with _qualified_input():
            report = evaluator.evaluate(
                factor_df,
                config=config,
                start=options.start,
                end=options.end,
            )
            validate_evaluation_input(self._lake_market, identity)
        return replace(
            report,
            factor_id=factor_id,
            factor_version=resolved_version,
            dataset_id=options.dataset_id,
            catalog_snapshot_id=options.catalog_snapshot_id,
            universe=options.universe,
            cost_bps=options.cost_bps,
            input_identity=identity,
        )

    def evaluate_series(
        self,
        factor_id: str,
        version: int | None = None,
        *,
        options: EvaluationOptions = _DEFAULT_OPTIONS,
        rolling_ir_window: int = DEFAULT_ROLLING_IR_WINDOW,
        saved_diagnostics: bool = False,
    ) -> FactorEvaluationSeries:
        """Compute per-date research diagnostics from pinned materialized inputs."""
        resolved_version = self._resolve_version(factor_id, version)

        factor_df, forward_returns, identity = self._read_factor_frame(
            factor_id,
            resolved_version,
            options=options,
            saved_diagnostics=saved_diagnostics,
        )

        evaluator = FactorEvaluator(
            forward_return_provider=forward_returns,
        )
        config = EvaluationConfig(
            asset_class=options.asset_class or forward_returns.asset_class,
            adj=options.adj,
            holding_period=options.holding_period,
            cost_bps=options.cost_bps,
            n_quantiles=options.n_quantiles,
            run_regime_ic=options.run_regime_ic,
            run_performance_attribution=options.run_performance_attribution,
        )
        with _qualified_input():
            series = evaluator.evaluate_series(
                factor_df,
                config=config,
                start=options.start,
                end=options.end,
                rolling_ir_window=rolling_ir_window,
                gross_only=saved_diagnostics,
                diagnostic_dates=forward_returns.diagnostic_dates(
                    options.holding_period
                )
                if saved_diagnostics
                else None,
            )
            quantiles = series.quantile_returns
            if quantiles is not None and not quantiles.is_empty():
                sample, instruments, exclusions = forward_returns.sample(
                    *series.period, series.holding_period, adj=options.adj
                )
                endpoints = quantiles.select("trade_date").join(
                    forward_returns.label_sessions(series.holding_period),
                    on="trade_date",
                    how="left",
                    maintain_order="left",
                    validate="1:1",
                )
                series = replace(
                    series,
                    ic=series.ic.join(
                        endpoints.select("trade_date", "session_ordinal"),
                        on="trade_date",
                        validate="1:1",
                        maintain_order="left",
                    ),
                    sample=sample,
                    gross_forward_returns=GrossForwardReturns(
                        label_end_dates=tuple(
                            date.fromisoformat(str(day))
                            for day in endpoints["exit_date"]
                        ),
                        quantiles=tuple(
                            QuantileForwardReturns(
                                quantile=i,
                                returns=tuple(quantiles[f"q_{i}"].to_list()),
                                sample_counts=tuple(quantiles[f"n_{i}"].to_list()),
                                expected_counts=tuple(quantiles[f"e_{i}"].to_list()),
                            )
                            for i in range(1, series.n_quantiles + 1)
                        ),
                        spread=tuple(quantiles["spread"].to_list()),
                        instruments=instruments,
                        label_exclusions=exclusions,
                    ),
                )
            validate_evaluation_input(self._lake_market, identity)
        return replace(
            series,
            factor_id=factor_id,
            factor_version=resolved_version,
            input_identity=identity,
        )

    def _resolve_version(
        self,
        factor_id: str,
        version: int | None,
    ) -> int:
        if version is not None:
            return version
        try:
            return self._artifact_reader.resolve_offline_version(factor_id)
        except DerivedError as exc:
            raise AppQueryError(
                f"无法解析因子 artifact 版本: factor_id={factor_id}",
                details={
                    "factor_id": factor_id,
                    "reason": "MATERIALIZED_INPUT_MISSING"
                    if isinstance(exc, DerivedNotFoundError)
                    else "ARTIFACT_READ_REFUSED",
                },
            ) from exc

    def _read_factor_frame(
        self,
        factor_id: str,
        resolved_version: int,
        *,
        options: EvaluationOptions,
        saved_diagnostics: bool = False,
    ) -> tuple[pl.DataFrame, ForwardReturnService, FactorEvaluationInput]:
        """Pin the materialized run and bind its Lake v2 forward-return service."""
        try:
            published = self._artifact_reader.read_publication(
                factor_id, resolved_version
            )
            raw_asset = options.asset_class or published.manifest.get("asset_class")
            asset_class: Literal["stock", "etf"] = (
                "etf" if str(raw_asset or "stock").lower() == "etf" else "stock"
            )
            dataset_key = (
                "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
            )
            data_version_id = published.manifest.get(
                "data_version_id"
            ) or self._lake_market.version_id(dataset_key)
            manifest_hash = published.manifest.get("manifest_hash")
            if not isinstance(data_version_id, str) or not isinstance(
                manifest_hash, str
            ):
                raise AppQueryError("factor input manifest identity missing")
            raw_limits = published.manifest.get("data_limitations")
            limitations = (
                tuple(str(item) for item in raw_limits)
                if isinstance(raw_limits, (list, tuple))
                else ()
            )
            identity = FactorEvaluationInput(
                data_version_id,
                published.run_id,
                manifest_hash,
                limitations,
            )
            try:
                cross_section = requires_membership_evidence(published.manifest)
            except ValueError as exc:
                raise AppQueryError(
                    str(exc), details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
                ) from exc

            forward_returns = ForwardReturnService(
                lake_market=self._lake_market,
                factor_frame=published.frame,
                options=ForwardReturnOptions(
                    asset_class=asset_class,
                    data_version_id=data_version_id,
                    saved_diagnostics=saved_diagnostics,
                    cross_section=cross_section,
                    decision_window=(
                        date.fromisoformat(options.start)
                        if options.start is not None
                        else None,
                        date.fromisoformat(options.end)
                        if options.end is not None
                        else None,
                    ),
                ),
            )
            factor_df = (
                forward_returns.candidate_frame
                if saved_diagnostics
                else forward_returns.factor_frame
            )
            if options.start is not None:
                factor_df = factor_df.filter(
                    pl.col("trade_date") >= pl.lit(options.start).cast(pl.Date)
                )
            if options.end is not None:
                factor_df = factor_df.filter(
                    pl.col("trade_date") <= pl.lit(options.end).cast(pl.Date)
                )
        except (DerivedError, AppQueryError, ValueError) as exc:
            if (
                isinstance(exc, AppQueryError)
                and exc.details.get("reason") == "MEMBERSHIP_EVIDENCE_MISSING"
            ):
                raise
            raise AppQueryError(
                f"因子 artifact 读取被拒绝: factor_id={factor_id} "
                + f"version={resolved_version}: {exc}",
                details={
                    "factor_id": factor_id,
                    "version": resolved_version,
                    "reason": "MATERIALIZED_INPUT_MISSING"
                    if isinstance(exc, DerivedNotFoundError)
                    else "ARTIFACT_READ_REFUSED",
                },
            ) from exc
        if factor_df.is_empty():
            raise AppQueryError(
                f"无物化输入可评估: factor_id={factor_id} version={resolved_version}",
                details={
                    "factor_id": factor_id,
                    "version": resolved_version,
                    "reason": "MATERIALIZED_INPUT_MISSING",
                },
            )
        return factor_df, forward_returns, identity


@contextmanager
def _qualified_input() -> Generator[None]:
    """Surface refused labels and invalid Lake versions at the application boundary."""
    try:
        yield
    except (AppQueryError, ValueError, AdjustmentFactorMissingError) as exc:
        if (
            isinstance(exc, AppQueryError)
            and exc.details.get("reason") == "LABEL_INPUT_UNAVAILABLE"
        ):
            raise
        raise AppQueryError(
            str(exc), details={"reason": "EVALUATION_INPUT_REFUSED"}
        ) from exc


def validate_evaluation_input(
    lake_market: LakeMarketReader, identity: FactorEvaluationInput
) -> None:
    """Validate that a saved evaluation's Lake v2 data version remains usable."""
    with _qualified_input():
        parsed = parse_lake_version_id(identity.data_version_id)
        if parsed is None:
            return
        dataset_key, pinned_gen = parsed
        wm = lake_market.catalog_store.get_watermark(dataset_key)
        if wm is None:
            raise AppQueryError(
                f"Lake v2 dataset watermark missing for {dataset_key!r}"
            )
        if wm.status == "failed":
            raise AppQueryError(
                f"Lake v2 dataset watermark is failed for {dataset_key!r}"
            )
        current_gen = lake_market.catalog_store.latest_generation_id(dataset_key)
        if pinned_gen > 0 and max(current_gen, wm.lake_generation_id) < pinned_gen:
            raise AppQueryError(
                f"Lake v2 generation {pinned_gen} missing for {dataset_key!r}"
            )
