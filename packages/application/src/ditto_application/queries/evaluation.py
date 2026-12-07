"""App-layer factor evaluation facade."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date

import polars as pl
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.services.canonical_data import CanonicalDataService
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
from ditto_features.services import DerivedArtifactReader

from ditto_application.exceptions import AppQueryError
from ditto_application.published_membership import uses_decision_membership
from ditto_application.queries.forward_return_service import ForwardReturnService

__all__ = ["EvaluationOptions", "FactorEvaluationFacade"]


@dataclass(frozen=True)
class EvaluationOptions:
    """
    评估配置参数.

    Attributes:
        start: 评估起始日期（``YYYY-MM-DD``）。``None`` 时取 artifact 中最早日期。
        end: 评估结束日期（``YYYY-MM-DD``）。``None`` 时取 artifact 中最新日期。
        holding_period: 前向收益持有期（交易日）。
        n_quantiles: 分位组数。
        asset_class: ``"stock"`` 或 ``"etf"``。
        adj: 复权类型（``"none"``、``"qfq"``、``"hfq"``）。
        run_regime_ic: 是否计算情景调整 IC（默认关闭）。
        run_performance_attribution: 是否计算绩效归因（默认关闭）。
        dataset_id: 评估使用的数据集标识。
        catalog_snapshot_id: 评估绑定的目录快照或证据标识。
        universe: 评估使用的 universe 标识。
        cost_bps: 成本后收益指标使用的换手成本（bps）。

    """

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
    App-layer entry point for factor evaluation.

    Coordinates artifact loading via :class:`DerivedArtifactReader`,
    forward-return computation via :class:`ForwardReturnService`, and
    metric aggregation via :class:`FactorEvaluator`.
    """

    def __init__(
        self,
        *,
        artifact_reader: DerivedArtifactReader,
        canonical: CanonicalDataService,
    ) -> None:
        self._artifact_reader = artifact_reader
        self._canonical = canonical

    def evaluate(
        self,
        factor_id: str,
        version: int | None = None,
        *,
        options: EvaluationOptions = _DEFAULT_OPTIONS,
    ) -> FactorEvaluationReport:
        """
        评估单个因子并返回完整报告.

        Args:
            factor_id: 衍生 artifact 标识符。
            version: artifact 版本。``None`` 时通过
                :meth:`DerivedArtifactReader.resolve_offline_version` 解析当前
                离线版本。解析失败（``DerivedError``）会被包装为
                :class:`AppQueryError`，并在 details 中保留 ``factor_id``。
            options: 评估配置。省略时使用合理默认值。

        Returns:
            :class:`FactorEvaluationReport`，``factor_id`` 与
            ``factor_version`` 来自请求参数（version 为解析后的值）。

        Raises:
            AppQueryError: version 解析失败时抛出，保留原始 ``DerivedError``
                为 ``__cause__``；无物化输入（空 artifact）时以
                ``MATERIALIZED_INPUT_MISSING`` 明确缺失，不回退即时计算。

        """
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

            self._canonical.assert_usable(identity.data_version_id)
        # The evaluator defaults to factor_id="unknown". Stamp request-level
        # identity and launch contract context so the report is auditable.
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
        """
        Compute per-date research diagnostics from pinned materialized inputs.

        Saved diagnostics use separate gross H-session observations. The legacy
        read-time path retains its historical series and offline access guard.
        """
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
            self._canonical.assert_usable(identity.data_version_id)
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
        """
        解析 artifact 版本；version 为 None 时查询当前离线版本.

        ``DerivedError`` 是 features 域异常（非 ``AppError`` 子类），必须包装为
        :class:`AppQueryError` 以保持 application 边界异常语义，同时保留
        ``__cause__`` 链与 ``factor_id`` 上下文。

        """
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
        """Pin the actual run, align availability, and bind its label publication."""
        try:
            published = self._artifact_reader.read_publication(
                factor_id, resolved_version
            )
            data_version_id = published.manifest.get("data_version_id")
            manifest_hash = published.manifest.get("manifest_hash")
            if not isinstance(data_version_id, str) or not isinstance(
                manifest_hash, str
            ):
                raise AppQueryError("factor input manifest identity missing")
            bound = self._canonical.bind(data_version_id)
            if published.manifest.get("data_limitations") != list(
                bound.manifest.inputs.limitations
            ):
                raise AppQueryError(
                    "factor input limitations differ from canonical publication"
                )
            identity = FactorEvaluationInput(
                data_version_id,
                published.run_id,
                manifest_hash,
                bound.manifest.inputs.limitations,
            )
            forward_returns = ForwardReturnService(
                canonical=self._canonical,
                publication=bound,
                factor_frame=published.frame,
                saved_diagnostics=saved_diagnostics,
                cross_section=uses_decision_membership(published.manifest),
                decision_window=(
                    date.fromisoformat(options.start)
                    if options.start is not None
                    else None,
                    date.fromisoformat(options.end)
                    if options.end is not None
                    else None,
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
    """Surface refused canonical labels and withdrawals at the application boundary."""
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
    canonical: CanonicalDataService, identity: FactorEvaluationInput
) -> None:
    """Reject withdrawn inputs and altered limitation claims on saved results."""
    with _qualified_input():
        bound = canonical.bind(identity.data_version_id)
        if identity.data_limitations != bound.manifest.inputs.limitations:
            raise AppQueryError(
                "factor evaluation limitations differ from canonical publication"
            )
