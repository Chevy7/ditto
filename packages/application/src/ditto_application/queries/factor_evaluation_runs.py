"""Read-model queries and projections over saved factor evaluation runs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ditto_data.services.canonical_data import CanonicalDataService
from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.run_records import FactorEvaluationRunRecord
from ditto_features.evaluation.sample import FactorEvaluationSample, GrossForwardReturns
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.evaluation import validate_evaluation_input
from ditto_application.queries.evidence_contracts import FactorEvidenceQuery

__all__ = [
    "FactorEvaluationRunDetailView",
    "FactorEvaluationRunQueryService",
    "FactorEvaluationRunSeriesView",
    "FactorEvaluationRunSummaryView",
    "IcSummaryView",
    "MonthlyIcView",
    "QuantileNavView",
    "to_factor_evaluation_run_detail",
    "to_factor_evaluation_run_summary",
]


@dataclass(frozen=True, slots=True)
class FactorEvaluationRunSummaryView:
    """Application-owned projection of one saved run's identity and stats."""

    run_id: str
    input_identity: FactorEvaluationInput
    factor_id: str
    factor_version: int
    period_start: date
    period_end: date
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    asset_class: str
    adj: str
    dataset_id: str
    catalog_snapshot_id: str
    universe: str
    cost_bps: float
    label_definition: str
    n_dates: int
    created_at: datetime
    sample: FactorEvaluationSample | None = None
    unavailable_reason: str | None = None
    corrects_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class QuantileNavView:
    """One quantile group's cumulative NAV path on the shared date axis."""

    quantile: int
    nav: tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class MonthlyIcView:
    """Monthly IC aggregation cell."""

    year: int
    month: int
    mean_ic: float | None
    days: int


@dataclass(frozen=True, slots=True)
class FactorEvaluationRunSeriesView:
    """Saved per-date series columns exactly as stored."""

    input_identity: FactorEvaluationInput
    factor_id: str
    factor_version: int
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    period_start: date
    period_end: date
    n_dates: int
    dates: tuple[str, ...]
    ic: tuple[float | None, ...]
    rolling_ir: tuple[float | None, ...]
    quantile_nav: tuple[QuantileNavView, ...]
    ls_nav: tuple[float | None, ...]
    monthly_ic: tuple[MonthlyIcView, ...]
    gross_forward_returns: GrossForwardReturns | None = None


@dataclass(frozen=True, slots=True)
class IcSummaryView:
    """IC time-series statistical summary saved with one run."""

    mean: float | None
    std: float | None
    icir: float | None
    t_stat: float | None
    p_value: float | None
    win_rate: float | None
    valid_days: int | None = None


@dataclass(frozen=True, slots=True)
class FactorEvaluationRunDetailView:
    """Saved series + summary for one run, ready for byte-stable readback."""

    summary: FactorEvaluationRunSummaryView
    ic_summary: IcSummaryView
    series: FactorEvaluationRunSeriesView


def to_factor_evaluation_run_summary(
    record: FactorEvaluationRunRecord, *, unavailable_reason: str | None = None
) -> FactorEvaluationRunSummaryView:
    """Project one saved run into its identity/stats summary view."""
    return FactorEvaluationRunSummaryView(
        run_id=record.run_id,
        input_identity=record.input_identity,
        factor_id=record.provenance.factor_id,
        factor_version=record.provenance.factor_version,
        period_start=date.fromisoformat(record.provenance.evaluation_period[0]),
        period_end=date.fromisoformat(record.provenance.evaluation_period[1]),
        holding_period=record.holding_period,
        n_quantiles=record.n_quantiles,
        rolling_ir_window=record.rolling_ir_window,
        asset_class=record.asset_class,
        adj=record.adj,
        dataset_id=record.provenance.dataset_id,
        catalog_snapshot_id=record.provenance.catalog_snapshot_id,
        universe=record.provenance.universe,
        cost_bps=record.provenance.cost_bps,
        label_definition=record.label_definition,
        n_dates=record.n_dates,
        created_at=record.created_at,
        sample=record.sample if unavailable_reason is None else None,
        unavailable_reason=unavailable_reason,
        corrects_run_id=record.corrects_run_id,
    )


def to_factor_evaluation_run_detail(
    record: FactorEvaluationRunRecord,
) -> FactorEvaluationRunDetailView:
    """Project one saved run with its summary and complete saved series."""
    summary = to_factor_evaluation_run_summary(record)
    statistics = record.ic_summary
    return FactorEvaluationRunDetailView(
        summary=summary,
        ic_summary=IcSummaryView(
            mean=statistics.mean if statistics is not None else None,
            std=statistics.std if statistics is not None else None,
            icir=statistics.icir if statistics is not None else None,
            t_stat=statistics.t_stat if statistics is not None else None,
            p_value=statistics.p_value if statistics is not None else None,
            win_rate=statistics.win_rate if statistics is not None else None,
            valid_days=sum(value is not None for value in record.ic),
        ),
        series=FactorEvaluationRunSeriesView(
            factor_id=summary.factor_id,
            input_identity=record.input_identity,
            factor_version=summary.factor_version,
            holding_period=summary.holding_period,
            n_quantiles=summary.n_quantiles,
            rolling_ir_window=summary.rolling_ir_window,
            period_start=summary.period_start,
            period_end=summary.period_end,
            n_dates=summary.n_dates,
            dates=record.dates,
            ic=record.ic,
            rolling_ir=record.rolling_ir,
            quantile_nav=tuple(
                QuantileNavView(quantile=column.quantile, nav=column.nav)
                for column in record.quantile_nav
            ),
            ls_nav=record.ls_nav,
            gross_forward_returns=record.gross_forward_returns,
            monthly_ic=tuple(
                MonthlyIcView(
                    year=cell.year,
                    month=cell.month,
                    mean_ic=cell.mean_ic,
                    days=cell.days,
                )
                for cell in record.monthly_ic
            ),
        ),
    )


class FactorEvaluationRunQueryService:
    """Exact saved-run reads; never re-evaluates and never writes artifacts."""

    def __init__(
        self, store: SQLiteFactorEvaluationRunStore, canonical: CanonicalDataService
    ) -> None:
        self._store = store
        self._canonical = canonical

    def get(self, factor_id: str, run_id: str) -> FactorEvaluationRunDetailView:
        """Return one saved run bound to its factor, or raise not-found."""
        record = self._store.get(run_id)
        if record is None or record.provenance.factor_id != factor_id:
            raise AppQueryError(
                f"评价运行不存在: factor_id={factor_id} run_id={run_id}",
                details={
                    "reason": "evaluation_run_not_found",
                    "factor_id": factor_id,
                    "run_id": run_id,
                },
            )
        validate_evaluation_input(self._canonical, record.input_identity)
        return to_factor_evaluation_run_detail(record)

    def get_matching_diagnostic(
        self, query: FactorEvidenceQuery
    ) -> FactorEvaluationRunRecord:
        """Resolve one saved diagnostic from its declared scope, without a fallback."""
        records = self._store.find_diagnostics(
            factor_id=query.factor_id,
            factor_version=query.factor_version,
            dataset_id=query.dataset_id,
            universe=query.universe,
            data_version_id=query.catalog_snapshot_id,
            period=(query.start, query.end),
        )
        if len(records) != 1:
            code, reason = (
                ("EVIDENCE_IDENTITY_REQUIRED", "factor_report_ambiguous")
                if records
                else ("EVIDENCE_NOT_FOUND", "factor_report_not_saved")
            )
            raise AppQueryError(
                f"saved factor evidence unavailable: {reason}",
                details={"code": code, "reason": reason, "factor_id": query.factor_id},
            )
        record = records[0]
        validate_evaluation_input(self._canonical, record.input_identity)
        return record

    def list_recent(
        self,
        factor_id: str,
        *,
        limit: int = 20,
    ) -> tuple[FactorEvaluationRunSummaryView, ...]:
        """List saved runs, attaching input refusals only to affected rows."""
        records = self._store.list_for_factor(factor_id, limit=limit)
        refusals: dict[str, str] = {}
        versions: set[str] = set()
        for record in records:
            try:
                validate_evaluation_input(self._canonical, record.input_identity)
            except AppQueryError as exc:
                if exc.details.get("reason") != "EVALUATION_INPUT_REFUSED":
                    raise
                refusals[record.run_id] = str(exc)
            else:
                versions.add(record.input_identity.data_version_id)

        # Observe revocations during manifest validation consistently across versions.
        unusable = self._canonical.unusable_versions(versions)
        return tuple(
            to_factor_evaluation_run_summary(
                record,
                unavailable_reason=refusals.get(record.run_id)
                or unusable.get(record.input_identity.data_version_id),
            )
            for record in records
        )
