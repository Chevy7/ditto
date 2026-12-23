"""
Immutable content-addressed factor evaluation run records.

One saved evaluation run pins the exact identity that produced its series
(factor artifact version, effective evaluation window, data sample identity,
and return definition) plus the complete per-date series the evaluator
already computed. Reopening a run later never re-evaluates: the stored
payload is the artifact.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import cast

import polars as pl
from ditto_platform.foundation import json_dumps_bytes

from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.report import ICSummary
from ditto_features.evaluation.sample import FactorEvaluationSample, GrossForwardReturns
from ditto_features.evaluation.series import FactorEvaluationSeries

__all__ = [
    "FACTOR_EVALUATION_LABEL_DEFINITION_V2",
    "FactorEvaluationRunRecord",
    "MonthlyIcObservation",
    "QuantileNavPath",
]

FACTOR_EVALUATION_LABEL_DEFINITION_V2 = (
    "factor-evaluation.label.available_cross_section.close_to_close.v2"
)
"""Label identity of the ``evaluate_series`` forward-return producer.

Versioned semantics: the forward return at session ``D`` is
``close[D + holding_period] / close[D] - 1`` computed by the app-layer
forward-return service (asset class and adjustment carried by the run's
return definition). Bumping this string is a label-semantics change and
therefore a comparability break against older runs.
"""

FACTOR_EVALUATION_LABEL_DEFINITION_V3 = (
    "factor-evaluation.label.available_cross_section.close_to_close.v3"
)

FACTOR_EVALUATION_LABEL_DEFINITION_V4 = (
    "factor-evaluation.label.decision_membership.close_to_close.v4"
)
FACTOR_EVALUATION_LABEL_DEFINITION_V5 = (
    "factor-evaluation.label.eligible_decision_section.close_to_close.v5"
)
FACTOR_EVALUATION_LABEL_DEFINITION_V6 = (
    "factor-evaluation.label.priced_decision_section.close_to_close.v6"
)
FACTOR_EVALUATION_LABEL_DEFINITION_V7 = (
    "factor-evaluation.label.priced_decision_section.close_to_close.v7"
)
FACTOR_EVALUATION_LABEL_DEFINITION_V8 = (
    "factor-evaluation.label.decision_day_quantiles.close_to_close.v8"
)
"""Quantile groups are fixed on every eligible finite decision-day value
*before* forward returns are attached. ``expected_counts`` carries the
assigned members next to the priced ``sample_counts``, so a missing future
price can no longer move another security across a quantile boundary.
"""
_LEGACY_SCHEMA_VERSION = 2
_DIAGNOSTIC_SCHEMA_VERSION = 3
_DECISION_MEMBERSHIP_SCHEMA_VERSION = 4
_ELIGIBILITY_SCHEMA_VERSION = 5
_PRICED_LABEL_SCHEMA_VERSION = 6
_EXCLUDED_LABEL_SCHEMA_VERSION = 7
_DECISION_DAY_GROUP_SCHEMA_VERSION = 8
_LABEL_DEFINITIONS = {
    _LEGACY_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V2,
    _DIAGNOSTIC_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V3,
    _DECISION_MEMBERSHIP_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V4,
    _ELIGIBILITY_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V5,
    _PRICED_LABEL_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V6,
    _EXCLUDED_LABEL_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V7,
    _DECISION_DAY_GROUP_SCHEMA_VERSION: FACTOR_EVALUATION_LABEL_DEFINITION_V8,
}
_RUN_ID_PREFIX = "factor-evaluation:sha256:"
_MONTHS_PER_YEAR = 12
_MIN_IC_SPREAD = 1e-12


def _ic_inference_available(
    schema_version: int, values: tuple[float | None, ...]
) -> bool:
    if schema_version < _DECISION_MEMBERSHIP_SCHEMA_VERSION:
        return True
    finite = [value for value in values if value is not None and math.isfinite(value)]
    return bool(finite) and (
        schema_version < _EXCLUDED_LABEL_SCHEMA_VERSION
        or max(finite) - min(finite) > _MIN_IC_SPREAD
    )


def _text(value: object, *, field_name: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{field_name} must be a non-empty unpadded string")
    return value


def _bounded_int(value: object, *, field_name: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field_name} must be an integer >= {minimum}")
    return value


def _float_series(
    value: object,
    *,
    field_name: str,
    expected_length: int,
) -> tuple[float | None, ...]:
    if not isinstance(value, tuple):
        raise ValueError(f"{field_name} must be a tuple of floats or nulls")
    items = tuple(cast("tuple[object, ...]", value))
    if len(items) != expected_length:
        raise ValueError(
            f"{field_name} must align with the trade-date axis length",
        )
    typed: list[float | None] = []
    for item in items:
        if item is None:
            typed.append(None)
        elif type(item) is float:
            typed.append(item)
        elif type(item) is int and not isinstance(item, bool):
            typed.append(float(item))
        else:
            raise ValueError(f"{field_name} must contain only floats or nulls")
    return tuple(typed)


@dataclass(frozen=True, slots=True)
class QuantileNavPath:
    """Cumulative NAV path for one quantile group on the shared date axis."""

    quantile: int
    nav: tuple[float | None, ...]

    def __post_init__(self) -> None:
        """Validate the quantile ordinal (NAV alignment checked by owner)."""
        _bounded_int(self.quantile, field_name="quantile", minimum=1)


@dataclass(frozen=True, slots=True)
class MonthlyIcObservation:
    """Monthly IC aggregation cell (year, month, mean IC, observation days)."""

    year: int
    month: int
    mean_ic: float | None
    days: int

    def __post_init__(self) -> None:
        """Validate the calendar cell shape."""
        _bounded_int(self.year, field_name="year", minimum=1)
        if type(self.month) is not int or not 1 <= self.month <= _MONTHS_PER_YEAR:
            raise ValueError("month must be within 1..12")
        _bounded_int(self.days, field_name="days", minimum=0)


@dataclass(frozen=True, slots=True)
class FactorEvaluationRunRecord:
    """
    One saved evaluation run: exact identity + complete series artifact.

    ``run_id`` is content-addressed over the request identity (provenance +
    return definition + schema version). The series arrays and summary ride
    in the stored payload but stay outside the identity preimage so retries
    converge on one run; a stored payload hash pins their integrity instead.
    ``created_at`` is display-only and never joins the identity.
    """

    provenance: R3FactorDiagnosticsProvenance
    input_identity: FactorEvaluationInput
    asset_class: str
    adj: str
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    label_definition: str
    n_dates: int
    dates: tuple[str, ...]
    ic: tuple[float | None, ...]
    rolling_ir: tuple[float | None, ...]
    quantile_nav: tuple[QuantileNavPath, ...]
    ls_nav: tuple[float | None, ...]
    monthly_ic: tuple[MonthlyIcObservation, ...]
    ic_summary: ICSummary | None
    created_at: datetime
    schema_version: int = field(default=_LEGACY_SCHEMA_VERSION)
    sample: FactorEvaluationSample | None = None
    gross_forward_returns: GrossForwardReturns | None = None
    corrects_run_id: str | None = None

    def __post_init__(self) -> None:
        """Fail closed on partial identity or inconsistent series shapes."""
        if (
            type(self.schema_version) is not int
            or self.schema_version not in _LABEL_DEFINITIONS
        ):
            raise ValueError("unsupported factor evaluation run schema_version")
        if type(self.provenance) is not R3FactorDiagnosticsProvenance:
            raise ValueError("provenance must be an R3FactorDiagnosticsProvenance")
        for name, allowed in (
            ("asset_class", ("stock", "etf")),
            ("adj", ("none", "qfq", "hfq")),
        ):
            value = _text(getattr(self, name), field_name=name)
            if value not in allowed:
                raise ValueError(f"{name} must be one of {allowed}")
        _bounded_int(self.holding_period, field_name="holding_period", minimum=1)
        _bounded_int(self.n_quantiles, field_name="n_quantiles", minimum=2)
        _bounded_int(self.rolling_ir_window, field_name="rolling_ir_window", minimum=2)
        if type(self.input_identity) is not FactorEvaluationInput:
            raise ValueError("factor evaluation requires actual input identity")
        expected_label = _LABEL_DEFINITIONS[self.schema_version]
        if self.label_definition != expected_label:
            raise ValueError("unsupported factor evaluation label definition")
        if self.corrects_run_id is not None and (
            self.schema_version < _ELIGIBILITY_SCHEMA_VERSION
            or not re.fullmatch(f"{_RUN_ID_PREFIX}[a-f0-9]{{64}}", self.corrects_run_id)
        ):
            raise ValueError("invalid factor evaluation correction identity")
        self._validate_series_shapes()
        self._validate_diagnostics()
        self._validate_ic_summary()
        monthly = self.monthly_ic
        if type(monthly) is not tuple or any(
            type(cell) is not MonthlyIcObservation for cell in monthly
        ):
            raise ValueError("monthly_ic must be a tuple of MonthlyIcObservation")
        if type(self.created_at) is not datetime or self.created_at.tzinfo is None:
            raise ValueError("created_at must be a timezone-aware datetime")
        object.__setattr__(self, "created_at", self.created_at.astimezone(UTC))

    def _validate_ic_summary(self) -> None:
        if not _ic_inference_available(self.schema_version, self.ic):
            if self.ic_summary is not None:
                raise ValueError("undefined IC must not have a statistical summary")
        elif type(self.ic_summary) is not ICSummary:
            raise ValueError("ic_summary must be an ICSummary")

    def _validate_series_shapes(self) -> None:
        """Align every series column onto the shared IC trade-date axis."""
        if type(self.n_dates) is not int or self.n_dates < 1:
            raise ValueError("a saved run must contain at least one evaluation date")
        # 序列共享 ic 帧的交易日轴；n_dates 是窗口内因子日期数——尾部持有期
        # 内无已成熟前向收益的日期不进入序列轴，两数允许不相等。
        if type(self.dates) is not tuple or not self.dates:
            raise ValueError("dates must be a non-empty tuple")
        for trade_date in self.dates:
            _text(trade_date, field_name="trade_date")
        axis_length = len(self.dates)
        for name in ("ic", "rolling_ir", "ls_nav"):
            object.__setattr__(
                self,
                name,
                _float_series(
                    getattr(self, name),
                    field_name=name,
                    expected_length=axis_length,
                ),
            )
        self._validate_quantile_paths(axis_length)

    def _validate_diagnostics(self) -> None:
        sample, gross = self.sample, self.gross_forward_returns
        if self.schema_version == _LEGACY_SCHEMA_VERSION:
            if sample is not None or gross is not None:
                raise ValueError("legacy factor evaluation cannot contain diagnostics")
            return
        if sample is None or gross is None or sample.asset_class != self.asset_class:
            raise ValueError(
                "factor evaluation diagnostics require actual sample evidence"
            )
        axis_length = len(self.dates)
        if (
            len(gross.label_end_dates) != axis_length
            or len(gross.spread) != axis_length
            or len(gross.instruments) != sample.instrument_count
            or tuple(column.quantile for column in gross.quantiles)
            != tuple(range(1, self.n_quantiles + 1))
            or any(len(column.returns) != axis_length for column in gross.quantiles)
            or any(
                end <= date.fromisoformat(start)
                for start, end in zip(self.dates, gross.label_end_dates, strict=True)
            )
        ):
            raise ValueError("factor evaluation diagnostics axes are inconsistent")

        if (
            sample.eligible_count is not None,
            sample.unpriced_label_count is not None,
        ) != (
            self.schema_version >= _ELIGIBILITY_SCHEMA_VERSION,
            self.schema_version >= _PRICED_LABEL_SCHEMA_VERSION,
        ):
            raise ValueError(
                "factor evaluation coverage differs from its interpretation"
            )
        if self.schema_version >= _DECISION_MEMBERSHIP_SCHEMA_VERSION:
            for column in gross.quantiles:
                counts = column.sample_counts
                if (
                    counts is None
                    or len(counts) != axis_length
                    or any(
                        (count == 0) != (value is None)
                        for count, value in zip(counts, column.returns, strict=True)
                    )
                ):
                    raise ValueError("quantile sample counts are inconsistent")
            if (
                sum(sum(column.sample_counts or ()) for column in gross.quantiles)
                != sample.labeled_count
            ):
                raise ValueError("quantile sample counts differ from labeled sample")
        self._validate_expected_counts(sample, gross)
        self._validate_label_exclusions(sample, gross)

    def _validate_expected_counts(
        self, sample: FactorEvaluationSample, gross: GrossForwardReturns
    ) -> None:
        """Only decision-day grouped runs may carry the members per group."""
        if self.schema_version >= _DECISION_DAY_GROUP_SCHEMA_VERSION:
            self._validate_decision_day_groups(sample, gross)
        elif any(column.expected_counts is not None for column in gross.quantiles):
            raise ValueError("factor evaluation expected counts differ from its schema")

    def _validate_decision_day_groups(
        self, sample: FactorEvaluationSample, gross: GrossForwardReturns
    ) -> None:
        """Each finite decision-day member joins one group; priced ones are labeled."""
        axis_length = len(self.dates)
        assigned = tuple(column.expected_counts or () for column in gross.quantiles)
        priced = tuple(column.sample_counts or () for column in gross.quantiles)
        if any(len(counts) != axis_length for counts in (*assigned, *priced)) or any(
            labeled > members
            for members, labeled in zip(assigned, priced, strict=True)
            for members, labeled in zip(members, labeled, strict=True)
        ):
            raise ValueError("quantile expected counts are inconsistent")
        # A carried series date is mature: every finite value is priced or
        # expired unpriced, and the groups must add up to that day's coverage.
        coverage = {row.trade_date: row for row in sample.daily_coverage or ()}
        for index, day in enumerate(self.dates):
            row = coverage.get(date.fromisoformat(day))
            if (
                row is None
                or row.immature_label_count
                or sum(counts[index] for counts in assigned) != row.valid_value_count
                or sum(counts[index] for counts in priced) != row.labeled_count
            ):
                raise ValueError(
                    "quantile membership differs from decision-day coverage"
                )

    def _validate_label_exclusions(
        self, sample: FactorEvaluationSample, gross: GrossForwardReturns
    ) -> None:
        exclusions = gross.label_exclusions
        if (exclusions is not None) != (
            self.schema_version >= _EXCLUDED_LABEL_SCHEMA_VERSION
        ):
            raise ValueError(
                "factor evaluation label exclusions differ from its schema"
            )
        if exclusions is None:
            return
        immature = sum(
            len(row.instrument_ids) for row in exclusions if row.reason == "immature"
        )
        total = sum(len(row.instrument_ids) for row in exclusions)
        if (
            immature != sample.immature_label_count
            or total - immature != sample.unpriced_label_count
        ):
            raise ValueError(
                "factor evaluation label exclusions differ from sample counts"
            )

    def _validate_quantile_paths(self, axis_length: int) -> None:
        """Require complete, unique, ordered quantile NAV paths."""
        quantiles = self.quantile_nav
        if type(quantiles) is not tuple or not quantiles:
            raise ValueError("quantile_nav must be a non-empty tuple")
        ords: list[int] = []
        for column in quantiles:
            if type(column) is not QuantileNavPath:
                raise ValueError("quantile_nav entries must be QuantileNavPath")
            _float_series(
                column.nav,
                field_name=f"quantile_nav[{column.quantile}]",
                expected_length=axis_length,
            )
            ords.append(column.quantile)
        if ords != sorted(set(ords)):
            raise ValueError("quantile_nav must be unique and ordered by quantile")

    @classmethod
    def from_series(
        cls,
        series: FactorEvaluationSeries,
        *,
        provenance: R3FactorDiagnosticsProvenance,
        asset_class: str,
        adj: str,
        rolling_ir_window: int,
        ic_summary_value: ICSummary,
        created_at: datetime,
    ) -> FactorEvaluationRunRecord:
        """
        Freeze one evaluated series into an immutable run record.

        The label identity is fixed to this module's versioned forward-return
        definition — the only label producer behind ``evaluate_series``.
        """
        if series.input_identity is None:
            raise ValueError("factor evaluation series lacks actual input identity")
        dates = tuple(
            str(value) for value in series.ic["trade_date"].cast(pl.String).to_list()
        )
        quantile_nav = tuple(
            QuantileNavPath(
                quantile=quantile,
                nav=tuple(
                    None if value is None else float(value)
                    for value in series.quantile_nav[f"q_{quantile}"].to_list()
                ),
            )
            for quantile in range(1, series.n_quantiles + 1)
            if f"q_{quantile}" in series.quantile_nav.columns
        )
        monthly = tuple(
            MonthlyIcObservation(
                year=int(row["year"]),
                month=int(row["month"]),
                mean_ic=(None if row["mean_ic"] is None else float(row["mean_ic"])),
                days=int(row["days"]),
            )
            for row in series.monthly_ic.to_dicts()
        )
        gross = series.gross_forward_returns
        schema_version = _LEGACY_SCHEMA_VERSION
        if series.sample is not None:
            schema_version = _DIAGNOSTIC_SCHEMA_VERSION
            if gross is not None and all(
                column.sample_counts is not None for column in gross.quantiles
            ):
                schema_version = (
                    _ELIGIBILITY_SCHEMA_VERSION
                    if series.sample.eligible_count is not None
                    else _DECISION_MEMBERSHIP_SCHEMA_VERSION
                )
                if series.sample.unpriced_label_count is not None:
                    schema_version = (
                        _EXCLUDED_LABEL_SCHEMA_VERSION
                        if gross.label_exclusions is not None
                        else _PRICED_LABEL_SCHEMA_VERSION
                    )
                    if all(
                        column.expected_counts is not None for column in gross.quantiles
                    ):
                        schema_version = _DECISION_DAY_GROUP_SCHEMA_VERSION
        ic = tuple(
            None if value is None else float(value)
            for value in series.ic["ic"].to_list()
        )
        available = _ic_inference_available(schema_version, ic)
        return cls(
            provenance=provenance,
            input_identity=series.input_identity,
            asset_class=asset_class,
            adj=adj,
            holding_period=series.holding_period,
            n_quantiles=series.n_quantiles,
            rolling_ir_window=rolling_ir_window,
            label_definition=_LABEL_DEFINITIONS[schema_version],
            n_dates=series.n_dates,
            dates=dates,
            ic=ic,
            rolling_ir=tuple(
                None if value is None else float(value)
                for value in series.rolling_ir["rolling_ir"].to_list()
            ),
            quantile_nav=quantile_nav,
            ls_nav=tuple(
                None if value is None else float(value)
                for value in series.ls_nav["ls_nav"].to_list()
            ),
            monthly_ic=monthly,
            ic_summary=ic_summary_value if available else None,
            created_at=created_at,
            schema_version=schema_version,
            sample=series.sample,
            gross_forward_returns=series.gross_forward_returns,
        )

    @property
    def run_id(self) -> str:
        """Return the stable content-addressed evaluation run identity."""
        return f"{_RUN_ID_PREFIX}{self.content_hash}"

    @property
    def content_hash(self) -> str:
        """Return the SHA-256 of the canonical request-identity preimage."""
        encoded = json_dumps_bytes(self.identity_payload, sort_keys=True)
        return hashlib.sha256(encoded).hexdigest()

    @property
    def identity_payload(self) -> dict[str, object]:
        """
        Return the deterministic request identity preimage.

        Series values, summary, and ``created_at`` are excluded: identical
        request identity converges on one run, and payload integrity is
        pinned separately by the store's payload hash.
        """
        return {
            "schema_version": self.schema_version,
            **(
                {"corrects_run_id": self.corrects_run_id}
                if self.corrects_run_id is not None
                else {}
            ),
            **(
                {"sample": self.sample.model_dump(mode="json", exclude_none=True)}
                if self.sample is not None
                else {}
            ),
            "input_identity": asdict(self.input_identity),
            "provenance": self.provenance.canonical_payload(),
            "return_definition": {
                "adj": self.adj,
                "asset_class": self.asset_class,
                "holding_period": self.holding_period,
                "label_definition": self.label_definition,
                "n_quantiles": self.n_quantiles,
                "rolling_ir_window": self.rolling_ir_window,
            },
        }

    @property
    def evidence_key(self) -> tuple[object, ...]:
        """
        Return what two reports of one factor must share to compete as evidence.

        This is the store's match filter restated on the record: a read names
        one factor, version, dataset, pool and evaluation window, then one data
        version as both the catalog snapshot and the materialized input (the
        last two fields).
        """
        provenance = self.provenance
        return (
            provenance.factor_id,
            provenance.factor_version,
            provenance.dataset_id,
            provenance.universe,
            provenance.evaluation_period,
            provenance.catalog_snapshot_id,
            self.input_identity.data_version_id,
        )

    @property
    def payload(self) -> dict[str, object]:
        """Return the complete stored payload (identity + series + summary)."""
        return {
            **self.identity_payload,
            **(
                {
                    "gross_forward_returns": self.gross_forward_returns.model_dump(
                        mode="json", exclude_none=True
                    )
                }
                if self.gross_forward_returns is not None
                else {}
            ),
            "created_at": _timestamp(self.created_at),
            "n_dates": self.n_dates,
            "dates": list(self.dates),
            "ic": list(self.ic),
            "rolling_ir": list(self.rolling_ir),
            "quantile_nav": [
                {"quantile": column.quantile, "nav": list(column.nav)}
                for column in self.quantile_nav
            ],
            "ls_nav": list(self.ls_nav),
            "monthly_ic": [
                {
                    "year": cell.year,
                    "month": cell.month,
                    "mean_ic": cell.mean_ic,
                    "days": cell.days,
                }
                for cell in self.monthly_ic
            ],
            "ic_summary": asdict(self.ic_summary)
            if self.ic_summary is not None
            else None,
        }

    def same_research_question_as(self, target: FactorEvaluationRunRecord) -> bool:
        """
        Whether this run answered the question ``target`` answered.

        The grouping method and what it produced may differ; caller labels
        must match but never stand in for the actual run and sample.
        """
        own, corrected = self.provenance, target.provenance
        return (
            self.input_identity == target.input_identity
            and self.sample is not None
            and self.sample == target.sample
            and own.factor_id == corrected.factor_id
            and own.factor_version == corrected.factor_version
            and own.dataset_id == corrected.dataset_id
            and own.universe == corrected.universe
            and own.evaluation_period == corrected.evaluation_period
            and self.asset_class == target.asset_class
            and self.adj == target.adj
            and self.holding_period == target.holding_period
            and self.n_quantiles == target.n_quantiles
            and self.rolling_ir_window == target.rolling_ir_window
            and own.cost_bps == corrected.cost_bps
        )

    def revises_the_data_version_of(self, target: FactorEvaluationRunRecord) -> bool:
        """Whether this run is ``target``'s report rebuilt on another data version."""
        own, former = self.evidence_key, target.evidence_key
        return own[:-2] == former[:-2] and own[-2:] != former[-2:]

    @classmethod
    def from_payload(cls, payload: object) -> FactorEvaluationRunRecord:
        """Rebuild one record from its stored canonical payload."""
        if not isinstance(payload, dict):
            raise ValueError("factor evaluation run payload must be an object")
        data = cast("dict[str, object]", payload)
        try:
            provenance_data = cast("dict[str, object]", data["provenance"])
            return_definition = cast("dict[str, object]", data["return_definition"])
            summary = cast("dict[str, object] | None", data["ic_summary"])
            evaluation_period = cast(
                "list[object]", provenance_data["evaluation_period"]
            )
            input_data = cast("dict[str, object]", data["input_identity"])
            limitations = input_data["data_limitations"]
            if not isinstance(limitations, (list, tuple)):
                raise ValueError("invalid factor evaluation data limitations")
            record = cls(
                provenance=R3FactorDiagnosticsProvenance(
                    # cast 而非 str()：非 str 的畸形值须原样流入 provenance
                    # 身份校验被拒（fail-closed），不得被静默 coerce。
                    factor_id=cast("str", provenance_data["factor_id"]),
                    factor_version=int(cast("int", provenance_data["factor_version"])),
                    evaluation_period=(
                        str(evaluation_period[0]),
                        str(evaluation_period[1]),
                    ),
                    dataset_id=str(provenance_data["dataset_id"]),
                    catalog_snapshot_id=str(provenance_data["catalog_snapshot_id"]),
                    universe=str(provenance_data["universe"]),
                    cost_bps=float(cast("float", provenance_data["cost_bps"])),
                ),
                input_identity=FactorEvaluationInput(
                    data_version_id=_text(
                        input_data["data_version_id"], field_name="data version"
                    ),
                    factor_run_id=_text(
                        input_data["factor_run_id"], field_name="factor run"
                    ),
                    factor_manifest_hash=_text(
                        input_data["factor_manifest_hash"], field_name="manifest hash"
                    ),
                    data_limitations=tuple(cast("list[str]", limitations)),
                ),
                asset_class=str(return_definition["asset_class"]),
                adj=str(return_definition["adj"]),
                holding_period=int(cast("int", return_definition["holding_period"])),
                n_quantiles=int(cast("int", return_definition["n_quantiles"])),
                rolling_ir_window=int(
                    cast("int", return_definition["rolling_ir_window"])
                ),
                label_definition=str(return_definition["label_definition"]),
                n_dates=int(cast("int", data["n_dates"])),
                dates=tuple(str(item) for item in cast("list[object]", data["dates"])),
                ic=tuple(cast("list[float | None]", data["ic"])),
                rolling_ir=tuple(cast("list[float | None]", data["rolling_ir"])),
                quantile_nav=tuple(
                    QuantileNavPath(
                        quantile=int(cast("int", column["quantile"])),
                        nav=tuple(cast("list[float | None]", column["nav"])),
                    )
                    for column in cast("list[dict[str, object]]", data["quantile_nav"])
                ),
                ls_nav=tuple(cast("list[float | None]", data["ls_nav"])),
                monthly_ic=tuple(
                    MonthlyIcObservation(
                        year=int(cast("int", cell["year"])),
                        month=int(cast("int", cell["month"])),
                        mean_ic=cast("float | None", cell["mean_ic"]),
                        days=int(cast("int", cell["days"])),
                    )
                    for cell in cast("list[dict[str, object]]", data["monthly_ic"])
                ),
                ic_summary=ICSummary(
                    mean=float(cast("float", summary["mean"])),
                    std=float(cast("float", summary["std"])),
                    icir=float(cast("float", summary["icir"])),
                    t_stat=float(cast("float", summary["t_stat"])),
                    p_value=float(cast("float", summary["p_value"])),
                    win_rate=float(cast("float", summary["win_rate"])),
                )
                if summary is not None
                else None,
                created_at=datetime.fromisoformat(str(data["created_at"])),
                schema_version=int(cast("int", data["schema_version"])),
                corrects_run_id=_text(
                    data["corrects_run_id"], field_name="corrected run"
                )
                if "corrects_run_id" in data
                else None,
                sample=FactorEvaluationSample.model_validate(data["sample"])
                if "sample" in data
                else None,
                gross_forward_returns=GrossForwardReturns.model_validate(
                    data["gross_forward_returns"]
                )
                if "gross_forward_returns" in data
                else None,
            )
        # IndexError：畸形短序列（如 evaluation_period 长度 <2 的下标访问）
        # 同属不可解码载荷，不得以裸 IndexError 逃逸破坏 fail-closed 契约。
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(
                "persisted factor evaluation run payload is not decodable"
            ) from exc
        return record


def _timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def record_payload_hash(record: FactorEvaluationRunRecord) -> str:
    """Hash the complete stored payload (series included) for tamper detection."""
    encoded = json_dumps_bytes(record.payload, sort_keys=True)
    return hashlib.sha256(encoded).hexdigest()
