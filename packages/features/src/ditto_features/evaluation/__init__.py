"""Factor evaluation module — metrics, report models, and evaluator."""

from ditto_features.evaluation.contracts import (
    ClosePriceProvider,
    ForwardReturnProvider,
    RiskFactorProvider,
)
from ditto_features.evaluation.report import (
    AttributionContribution,
    FactorEvaluationReport,
    FactorExposureResult,
    FamaMacBethResult,
    ICSummary,
    LongShortResult,
    PerformanceAttributionResult,
    RegimeICResult,
    TailRiskMetrics,
)
from ditto_features.evaluation.run_records import (
    FACTOR_EVALUATION_LABEL_DEFINITION_V1,
    FactorEvaluationRunRecord,
    MonthlyIcObservation,
    QuantileNavPath,
)
from ditto_features.evaluation.series import (
    FactorEvaluationSeries,
)

__all__ = [
    "FACTOR_EVALUATION_LABEL_DEFINITION_V1",
    "AttributionContribution",
    "ClosePriceProvider",
    "FactorEvaluationReport",
    "FactorEvaluationRunRecord",
    "FactorEvaluationSeries",
    "FactorExposureResult",
    "FamaMacBethResult",
    "ForwardReturnProvider",
    "ICSummary",
    "LongShortResult",
    "MonthlyIcObservation",
    "PerformanceAttributionResult",
    "QuantileNavPath",
    "RegimeICResult",
    "RiskFactorProvider",
    "TailRiskMetrics",
]
