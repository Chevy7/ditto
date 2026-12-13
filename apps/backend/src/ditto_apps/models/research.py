"""Research catalog and factor evaluation API DTOs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from ditto_application.processes.research.create_factor_evaluation_run import (
    DEFAULT_DIAGNOSTIC_ADJUSTMENT,
)
from ditto_platform.foundation.json_types import JsonValue
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CreateFactorEvaluationRunBody",
    "FactorDailyCoverageResponse",
    "FactorDescriptorResponse",
    "FactorEvaluationInputResponse",
    "FactorEvaluationRunDetailResponse",
    "FactorEvaluationRunSummaryResponse",
    "FactorEvaluationSampleResponse",
    "FactorEvaluationSeriesResponse",
    "FactorLabelExclusionResponse",
    "GrossForwardReturnsResponse",
    "ICSummaryResponse",
    "MonthlyIcCell",
    "QuantileForwardReturnsResponse",
    "QuantileNavColumn",
]


class FactorDescriptorResponse(BaseModel):
    """API view of one governed core-factor descriptor."""

    factor_id: str
    resolved_payload: dict[str, JsonValue]

    model_config = ConfigDict(strict=True, extra="ignore")


class FactorEvaluationInputResponse(BaseModel):
    """Verified value/label source, preserved on reports and saved runs."""

    model_config = ConfigDict(frozen=True, from_attributes=True)
    data_version_id: str
    factor_run_id: str
    factor_manifest_hash: str
    data_limitations: list[str]


class FactorEvaluationSampleResponse(BaseModel):
    """Verified sample, coverage and publication information cutoff."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    asset_class: Literal["stock", "etf"]
    scope_key: str
    source: str
    source_observations: list[str]
    knowledge_cutoff: datetime
    sample_hash: str
    instrument_count: int
    candidate_count: int
    valid_value_count: int
    labeled_count: int
    null_value_count: int
    nonfinite_value_count: int
    unaligned_count: int
    eligible_count: int | None = None
    missing_row_count: int | None = None
    immature_label_count: int | None = None
    unpriced_label_count: int | None = None


class FactorDailyCoverageResponse(BaseModel):
    """Observed and eligible security-session counts for a decision day."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    trade_date: date
    eligible_count: int
    candidate_count: int
    valid_value_count: int
    labeled_count: int
    immature_label_count: int
    unpriced_label_count: int
    nontradable_label_count: int


class QuantileForwardReturnsResponse(BaseModel):
    """Equal-weight gross close-to-close returns as fractions."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    quantile: int
    returns: list[float | None]
    sample_counts: list[int] | None = Field(
        default=None, description="逐日有可定价标签的组成员数。"
    )
    expected_counts: list[int] | None = Field(
        default=None,
        description=(
            "逐日在决策日划入该组的成员数(固定当日全部有限因子值后才接入未来标签)。"
            "仅决策日分组口径的运行携带, 旧运行为空。"
        ),
    )


class FactorLabelExclusionResponse(BaseModel):
    """Exact decision, exit, reason and affected instrument identities."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    trade_date: date
    exit_date: date | None
    reason: str
    instrument_ids: list[int]


class GrossForwardReturnsResponse(BaseModel):
    """H-session observations on the Rank IC dates. Holding windows may overlap."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    label_end_dates: list[date]
    quantiles: list[QuantileForwardReturnsResponse]
    spread: list[float | None]
    instruments: list[str]
    label_exclusions: list[FactorLabelExclusionResponse] | None = None


class FactorEvaluationSeriesResponse(BaseModel):
    """
    Per-date factor evaluation series columns.

    Shared by the deprecated read-time-compute endpoint and the saved
    evaluation-run artifact readback (byte-stable as stored).

    Saved diagnostics use realized forward labels for research only. The
    deprecated read-time-compute endpoint remains offline-only.
    """

    model_config = ConfigDict(frozen=True)

    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    period_start: date
    period_end: date
    n_dates: int
    dates: list[str]
    ic: list[float | None]
    rolling_ir: list[float | None]
    quantile_nav: list[QuantileNavColumn] = Field(
        description="Legacy compounded quantile values. Null for gross diagnostics."
    )
    ls_nav: list[float | None] = Field(
        description="Legacy compounded spread values. Null cells for gross diagnostics."
    )
    monthly_ic: list[MonthlyIcCell]
    gross_forward_returns: GrossForwardReturnsResponse | None = None


class QuantileNavColumn(BaseModel):
    """Cumulative NAV path for one quantile group."""

    model_config = ConfigDict(frozen=True)

    quantile: int
    nav: list[float | None]


class MonthlyIcCell(BaseModel):
    """Monthly IC aggregation cell for the heatmap."""

    model_config = ConfigDict(frozen=True)

    year: int
    month: int
    mean_ic: float | None
    days: int


class CreateFactorEvaluationRunBody(BaseModel):
    """
    Explicit evaluation-run creation body.

    Pins evaluation options. The saved sample is derived from the materialized
    factor and its canonical publication. Legacy caller labels are annotations.
    """

    model_config = ConfigDict(frozen=True)

    version: int | None = Field(
        default=None, ge=1, description="衍生 artifact 版本(缺省解析离线版本)"
    )
    corrects_run_id: str | None = Field(
        default=None, pattern=r"^factor-evaluation:sha256:[a-f0-9]{64}$"
    )
    start_date: date | None = Field(default=None, description="评估起始日(含)")
    end_date: date | None = Field(default=None, description="评估结束日(含)")
    holding_period: int = Field(
        default=5, ge=1, le=60, description="前向收益持有期(交易日)"
    )
    n_quantiles: int = Field(default=5, ge=2, le=10, description="分位组数")
    rolling_ir_window: int = Field(
        default=20, ge=2, le=250, description="滚动 IR 窗口(交易日)"
    )
    asset_class: Literal["stock", "etf"] = Field(default="etf", description="资产类别")
    adj: Literal["none", "qfq", "hfq"] = Field(
        default=DEFAULT_DIAGNOSTIC_ADJUSTMENT, description="复权类型"
    )
    dataset_id: str | None = Field(
        default=None, min_length=1, description="人工数据集标签"
    )
    catalog_snapshot_id: str | None = Field(
        default=None, min_length=1, description="人工快照标签"
    )
    universe: str | None = Field(
        default=None, min_length=1, description="人工证券池标签"
    )
    cost_bps: float = Field(
        default=0.0, ge=0.0, description="历史请求兼容字段 (不参与毛收益计算)"
    )


class ICSummaryResponse(BaseModel):
    """IC time-series statistical summary saved with one evaluation run."""

    model_config = ConfigDict(frozen=True)

    mean: float
    std: float
    icir: float
    t_stat: float
    p_value: float
    win_rate: float
    valid_days: int | None = None


class FactorEvaluationRunSummaryResponse(BaseModel):
    """API summary of one saved evaluation run (identity + saved stats)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    period_start: date
    period_end: date
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    asset_class: Literal["stock", "etf"]
    adj: Literal["none", "qfq", "hfq"]
    dataset_id: str
    catalog_snapshot_id: str
    universe: str
    cost_bps: float
    label_definition: str
    corrects_run_id: str | None = None
    n_dates: int
    created_at: datetime
    sample: FactorEvaluationSampleResponse | None = None
    unavailable_reason: str | None = None


class FactorEvaluationRunDetailResponse(BaseModel):
    """Saved series + summary for one evaluation run, read back as stored."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    period_start: date
    period_end: date
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    asset_class: Literal["stock", "etf"]
    adj: Literal["none", "qfq", "hfq"]
    dataset_id: str
    catalog_snapshot_id: str
    universe: str
    cost_bps: float
    label_definition: str
    corrects_run_id: str | None = None
    n_dates: int
    created_at: datetime
    sample: FactorEvaluationSampleResponse | None = None
    ic_summary: ICSummaryResponse = Field(
        description="旧版兼容统计。可计算性和展示数值使用 ic_statistics。"
    )
    ic_statistics: ICSummaryResponse | None = Field(
        default=None, description="可计算 Rank IC 汇总。有效日或时序变异不足时为空。"
    )
    daily_coverage: list[FactorDailyCoverageResponse] | None = None
    series: FactorEvaluationSeriesResponse
