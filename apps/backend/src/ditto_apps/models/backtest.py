"""回测 API 模型."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date
from math import isfinite, nan
from typing import Any, Literal, cast

from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_kernel.strategy import ImpactModel
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from ditto_apps.models._iso_dates import DateField
from ditto_apps.models.backtest_dual_speed import TearsheetAnalyticsResponse
from ditto_apps.models.strategies import StrategyFullBacktestResponse

# Local defaults avoid repeated literal magic numbers.
# Commission defaults mirror ditto_kernel.trading constants.
# Pydantic + from __future__ import annotations requires local defaults
# because kernel imports get removed by the unused-import linter pass.
_DEFAULT_COMMISSION_RATE: float = 0.0003
_DEFAULT_COMMISSION_MIN: float = 5.0
_DEFAULT_STAMP_DUTY_RATE: float = 0.001
_DEFAULT_SLIPPAGE_BPS: float = 1.0

# Compile-time guard: values must stay in sync with ditto_kernel.trading constants.
assert _DEFAULT_COMMISSION_RATE == 0.0003  # noqa: S101


class BacktestFinancialCoverage(BaseModel):
    """Visible and jointly usable members of one dated strategy decision."""

    decision_date: str
    knowledge_cutoff: str
    candidate_count: int = Field(
        description="Members in the fixed universe on the decision date."
    )
    common_count: int
    eligible_candidate_count: int | None = Field(
        default=None,
        description="Members eligible after price, execution, and warmup checks.",
    )
    statement_qualification: list[str] = Field(
        default_factory=list,
        description="Dated statement coverage and exclusion counts.",
    )


class RunResponse(BaseModel):
    """运行记录响应."""

    run_id: str = Field(description="运行唯一标识")
    strategy_id: str = Field(description="策略 ID")
    strategy_version: str = Field(default="", description="策略版本号")
    mode: str = Field(default="backtest", description="运行模式")
    status: str = Field(description="运行状态")
    started_at: str = Field(default="", description="开始时间 (ISO 8601)")
    completed_at: str = Field(default="", description="完成时间 (ISO 8601)")
    error_message: str = Field(default="", description="错误信息")
    parent_run_id: str = Field(default="", description="父运行 ID (重试场景)")
    benchmark_return: float | None = Field(
        default=None, description="基准收益率 (0..1 小数)"
    )
    progress_pct: float = Field(default=0.0, description="运行进度百分比")
    current_step: str = Field(default="", description="当前步骤描述")
    completed_days: int = Field(default=0, description="已完成交易日数")
    total_days: int = Field(default=0, description="总交易日数")
    report_state: Literal["available", "missing", "no_trades"] | None = Field(
        default=None, description="已完成运行的报告状态"
    )
    frequency_issue: str | None = Field(
        default=None, description="已由订单审计证实错配的原声明频率"
    )
    spec_hash: str | None = Field(
        default=None,
        description="策略配置规范指纹 (StrategySpecV3 或 canonical SHA-256)",
    )
    engine_track: Literal["track1", "track2"] | None = Field(
        default=None, description="回测引擎轨道 (track1 向量初筛 / track2 事件终验)"
    )
    strategy_name: str | None = Field(default=None, description="策略中文名称")
    start_date: str | None = Field(
        default=None, description="回测可比起始日期 (YYYY-MM-DD)"
    )
    end_date: str | None = Field(
        default=None, description="回测可比结束日期 (YYYY-MM-DD)"
    )
    annualized_return: float | None = Field(
        default=None, description="年化收益率 (0..1 小数)"
    )
    sharpe_ratio: float | None = Field(default=None, description="夏普比率")
    max_drawdown: float | None = Field(default=None, description="最大回撤 (0..1 小数)")
    turnover: float | None = Field(default=None, description="换手率 (0..1 小数)")
    total_cost: float | None = Field(default=None, description="累计交易成本 (CNY)")
    report_availability: (
        Literal[
            "ready",
            "missing_nav_series",
            "legacy_incompatible",
            "corrupted_artifact",
            "identity_mismatch",
            "transient_read_error",
        ]
        | None
    ) = Field(default=None, description="报告与关键制品可用性分类")
    missing_artifacts: tuple[str, ...] = Field(
        default=(), description="缺失的关键制品文件名列表"
    )
    rerun_mode: Literal["reproduce", "modified_rerun"] | None = Field(
        default=None, description="重跑模式 (严格复现/改参重跑)"
    )

    model_config = ConfigDict(strict=True, extra="ignore")


class RunsQueryParams(BaseModel):
    """运行列表查询参数."""

    strategy_id: str | None = Field(default=None, description="策略 ID")
    status: str | None = Field(default=None, description="运行状态")
    start_date: DateField = Field(default=None, description="开始日期")
    end_date: DateField = Field(default=None, description="结束日期")
    limit: int = Field(default=100, ge=1, le=1000, description="每页数量")
    offset: int = Field(default=0, ge=0, description="偏移量")

    model_config = ConfigDict(strict=True, extra="ignore")


class TradeResponse(BaseModel):
    """成交记录响应."""

    trade_date: str = Field(default="", description="成交日期 (YYYY-MM-DD)")
    instrument_id: int = Field(default=0, description="标的 ID")
    direction: str = Field(default="", description="交易方向 (buy/sell)")
    entry_date: str = Field(default="", description="建仓日期 (YYYY-MM-DD)")
    exit_date: str = Field(default="", description="平仓日期 (YYYY-MM-DD)")
    entry_price: float = Field(default=0.0, description="建仓价格")
    exit_price: float = Field(default=0.0, description="平仓价格")
    quantity: float = Field(default=0.0, description="成交数量")
    pnl: float = Field(default=0.0, description="盈亏金额")
    symbol: str | None = Field(default=None, description="证券代码")
    commission: float | None = Field(default=None, description="佣金")
    stamp_duty: float | None = Field(default=None, description="印花税")
    transfer_fee: float | None = Field(default=None, description="过户费")
    slippage: float | None = Field(default=None, description="滑点成本")
    total_fee: float | None = Field(default=None, description="费用合计")

    model_config = ConfigDict(strict=True, extra="ignore")


class AuditRecordResponse(BaseModel):
    """审计记录响应."""

    id: int = Field(default=0, description="记录 ID")
    run_id: str = Field(default="", description="运行 ID")
    trade_date: str = Field(default="", description="交易日期 (YYYY-MM-DD)")
    record_type: str = Field(default="", description="审计记录类型")
    instrument_id: int | None = Field(default=None, description="标的 ID")
    payload: dict[str, Any] = Field(default_factory=dict, description="审计载荷内容")
    created_at: str = Field(default="", description="创建时间 (ISO 8601)")

    model_config = ConfigDict(strict=True, extra="ignore")


def _parse_payload(raw: object) -> dict[str, Any]:
    """解析审计 payload 字段."""
    if isinstance(raw, str):
        return json.loads(raw)
    if isinstance(raw, dict):
        return cast(dict[str, Any], raw)
    return {}


def to_audit_record_response(row: dict[str, Any]) -> AuditRecordResponse:
    """将审计行 dict 转为 API 响应."""
    return AuditRecordResponse(
        id=int(row.get("id", 0)),
        run_id=str(row.get("run_id", "")),
        trade_date=str(row.get("trade_date", "")),
        record_type=str(row.get("record_type", "")),
        instrument_id=row.get("instrument_id"),
        payload=_parse_payload(row.get("payload", "{}")),
        created_at=str(row.get("created_at", "")),
    )


class BenchmarkNavResponse(BaseModel):
    """基准 NAV 序列响应."""

    run_id: str = Field(description="运行 ID")
    dates: list[str] = Field(default_factory=list, description="日期序列 (YYYY-MM-DD)")
    navs: list[float] = Field(default_factory=list, description="净值序列")
    benchmark_return: float | None = Field(
        default=None, description="基准收益率 (0..1 小数)"
    )

    model_config = ConfigDict(strict=True, extra="ignore")


def _coerce_impact_model(v: object) -> ImpactModel:
    """Coerce string or ImpactModel to ImpactModel (for Pydantic strict mode)."""
    if isinstance(v, ImpactModel):
        return v
    if isinstance(v, str):
        try:
            return ImpactModel(v)
        except ValueError:
            valid = [m.value for m in ImpactModel]
            msg = f"非法 impact_model 值: {v!r}, 合法值: {valid}"
            raise ValueError(msg) from None
    msg = f"impact_model must be str or ImpactModel, got {type(v).__name__}"
    raise TypeError(msg)


class CostConfigRequest(BaseModel):
    """成本模型配置请求 — A 股标准费率默认值."""

    commission_rate: float = Field(
        default=_DEFAULT_COMMISSION_RATE,
        ge=0,
        description="佣金费率",
    )
    commission_min: float = Field(
        default=_DEFAULT_COMMISSION_MIN,
        ge=0,
        description="最低佣金(元)",
    )
    stamp_duty_rate: float = Field(
        default=_DEFAULT_STAMP_DUTY_RATE,
        ge=0,
        description="印花税税率(卖出)",
    )
    slippage_bps: float = Field(
        default=_DEFAULT_SLIPPAGE_BPS,
        ge=0,
        description="滑点(bps)",
    )
    impact_model: ImpactModel = Field(
        default=ImpactModel.NONE,
        description="冲击成本模型",
    )
    impact_y: float | None = Field(
        default=None,
        ge=0,
        description="平方根市场冲击系数 Y (省略默认 0.25)",
    )
    max_adv_participation: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="单日 ADV_20d 最大参与率上限 (省略默认 0 表示不限流)",
    )
    price_mode: Literal["close", "next_open", "next_vwap"] | None = Field(
        default=None,
        description=(
            "市价单执行价格口径 (close / next_open / next_vwap, 省略默认 close)"
        ),
    )

    model_config = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)

    @field_validator("impact_model", mode="before")
    @classmethod
    def _validate_impact_model(cls, v: object) -> ImpactModel:
        return _coerce_impact_model(v)


_STRICT_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CreateBacktestRunRequest(BaseModel):
    """创建单轨 5 积木异步回测运行请求."""

    strategy_id: str = Field(..., min_length=1, description="5 积木策略 ID")
    strategy_version: int | None = Field(
        default=None,
        gt=0,
        description="精确策略版本; 省略时优先取 Active 版本, 无 Active 时取最新版本",
    )
    expected_spec_hash: str | None = Field(default=None, min_length=1)
    studio_validation: bool = Field(
        default=False,
        strict=True,
        description="按策略工作室终验口径计算滚动验证和容量曲线",
    )
    start_date: str = Field(..., min_length=1, description="起始日期 (YYYY-MM-DD)")
    end_date: str = Field(..., min_length=1, description="结束日期 (YYYY-MM-DD)")
    as_of_date: DateField = Field(
        default=None,
        description="业务截止日期 (YYYY-MM-DD); 省略时默认等于 end_date",
    )
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = Field(
        default="POST_CLOSE",
        description="业务截止时相 (PRE_OPEN / POST_CLOSE)",
    )
    initial_cash: float = Field(
        default=DEFAULT_INITIAL_CASH,
        gt=0,
        description="初始资金",
    )
    cost_config: CostConfigRequest | None = Field(
        default=None,
        description="可选成本覆盖配置",
    )
    parent_run_id: str | None = Field(
        default=None,
        min_length=1,
        description="修正重算所依据的已完成父运行 ID",
    )
    rerun_mode: Literal["modified_rerun"] | None = Field(
        default=None,
        description="修改输入时显式选择修正重算。原样复现请从原报告调用 retry",
    )
    input_diff: dict[str, object] | None = Field(
        default=None,
        description="修正重算时必填。reason 须说明相对父运行的参数、区间或成本差异",
    )

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    @field_validator("start_date", "end_date", mode="after")
    @classmethod
    def _validate_strict_iso_date_str(cls, v: str) -> str:
        if _STRICT_ISO_DATE_RE.fullmatch(v) is None:
            raise ValueError("Expected canonical YYYY-MM-DD calendar date")
        date.fromisoformat(v)
        return v

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_strict_as_of_date(cls, v: object) -> object:
        if v is None or type(v) is date:
            return v
        if not isinstance(v, str) or _STRICT_ISO_DATE_RE.fullmatch(v) is None:
            raise ValueError("Expected canonical YYYY-MM-DD calendar date")
        return v


class BacktestRunTriggerResponse(BaseModel):
    """回测触发响应."""

    run_id: str
    strategy_id: str
    status: str = "pending"

    model_config = ConfigDict(strict=True, extra="ignore")


class CancelRunResponse(BaseModel):
    """取消运行响应."""

    run_id: str
    status: str = "cancelled"

    model_config = ConfigDict(strict=True, extra="ignore")


class RetryRunResponse(BaseModel):
    """重试运行响应."""

    run_id: str
    parent_run_id: str
    status: str = "pending"

    model_config = ConfigDict(strict=True, extra="ignore")


class ResumeRunResponse(BaseModel):
    """checkpoint 恢复运行响应."""

    run_id: str
    parent_run_id: str
    status: str = "pending"

    model_config = ConfigDict(strict=True, extra="ignore")


class NavPointResponse(BaseModel):
    """NAV 序列数据点."""

    trade_date: str = Field(description="交易日期 (YYYY-MM-DD)")
    nav: float = Field(description="净值")

    model_config = ConfigDict(strict=True, extra="ignore")


class AggregatedTradeStatsResponse(BaseModel):
    """汇总交易统计."""

    total_trades: int = Field(default=0)
    long_trades: int = Field(default=0)
    short_trades: int = Field(default=0)
    win_trades: int = Field(default=0)
    loss_trades: int = Field(default=0)
    win_rate: float = Field(default=0.0)
    profit_factor: float = Field(
        default=0.0, exclude_if=lambda value: not isfinite(value)
    )
    avg_win: float = Field(default=0.0)
    avg_loss: float = Field(default=0.0)
    avg_win_loss_ratio: float = Field(
        default=0.0, exclude_if=lambda value: not isfinite(value)
    )
    max_consecutive_wins: int = Field(default=0)
    max_consecutive_losses: int = Field(default=0)
    avg_holding_days: float = Field(default=0.0)
    median_holding_days: float = Field(default=0.0)
    best_trade: float = Field(default=0.0)
    worst_trade: float = Field(default=0.0)
    avg_trade_return_rate: float = Field(default=0.0)

    model_config = ConfigDict(strict=True, extra="ignore", from_attributes=True)

    @field_validator("profit_factor", "avg_win_loss_ratio", mode="before")
    @classmethod
    def omit_undefined_ratio(cls, value: object) -> object:
        """Orjson saves non-finite ratios as null; omit only these optional values."""
        return nan if value is None else value


class AlphaStatsResponse(BaseModel):
    """绩效分析统计."""

    annualized_return: float = Field(default=0.0)
    annualized_volatility: float = Field(default=0.0)
    sharpe_ratio: float = Field(default=0.0)
    sortino_ratio: float = Field(default=0.0)
    max_drawdown: float = Field(default=0.0)
    max_drawdown_duration_days: int = Field(default=0)
    calmar_ratio: float = Field(default=0.0)
    information_ratio: float | None = Field(default=None)
    tracking_error: float | None = Field(default=None)
    beta: float | None = Field(default=None)
    alpha_annualized: float | None = Field(default=None)
    total_turnover: float = Field(default=0.0)
    avg_turnover_per_rebalance: float = Field(default=0.0)
    total_fees: float = Field(default=0.0)
    total_slippage: float | None = Field(default=None)
    net_return_after_cost: float = Field(default=0.0)
    cost_drag: float = Field(default=0.0)

    model_config = ConfigDict(strict=True, extra="ignore")


class BacktestUsageContextResponse(BaseModel):
    """Report scope is descriptive evidence, never a promotion authorization."""

    intended_use: str = "unclassified"
    historical_availability: str = "not_certified"
    sample_pool: str = "unknown"
    input_instrument_ids: list[int] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    model_config = ConfigDict(strict=True, extra="ignore")


class FeeScheduleResponse(BaseModel):
    """Exact dated rates consumed by a saved fill; CNY per share for nominal fees."""

    instrument_id: int
    as_of_date: str
    commission_rate: float
    min_commission: float
    stamp_duty_rate: float
    transfer_fee_rate: float
    transfer_fee_per_share: float


class FeeBillResponse(BaseModel):
    """One actual fill, including entries that remain open at the end of the run."""

    fill_id: str
    order_id: str
    instrument_id: int
    symbol: str
    trade_date: str
    direction: Literal["buy", "sell"]
    quantity: int
    price: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    total_fee: float
    schedule: FeeScheduleResponse


class FeeStatementResponse(BaseModel):
    """Persisted bill and research assumptions, never recomputed by a GET."""

    currency: Literal["CNY"]
    policy: str
    rules_observed_at: str
    source_ref: str
    final_cash: float | None
    fills: list[FeeBillResponse]


class DividendEventResponse(BaseModel):
    """Implemented source facts and the actual record-date entitlement."""

    event_id: str
    # Reports saved before ETF distributions existed hold only stock events.
    asset_class: Literal["stock", "etf"] = "stock"
    instrument_id: int
    source_ticker: str
    source_snapshot_id: str
    announcement_date: str
    record_date: str
    ex_date: str
    pay_date: str | None
    gross_per_share: float
    registered_quantity: int
    share_ratio: float
    listing_date: str | None
    taxable_share_income: float
    share_tax_basis: str


class DividendEntryResponse(BaseModel):
    event_id: str
    day: str
    kind: Literal[
        "receivable",
        "cash_payment",
        "tax_reserved",
        "tax_payment",
        "share_credit",
        "share_release",
        "share_tax_payment",
        "share_conversion",
    ]
    amount: float
    quantity: int
    acquired: str


class DividendConversionResponse(BaseModel):
    """A maintainer-declared exchange-traded fund share conversion (#762)."""

    event_id: str
    instrument_id: int
    source_ticker: str
    source_snapshot_id: str
    announcement_date: str
    effective_date: str
    ratio: float
    rounding_note: str


class DividendPositionResponse(BaseModel):
    source_ticker: str
    locked_quantity: int
    total_cost: float
    instrument_id: int
    quantity: int
    available_quantity: int
    average_cost: float
    market_value: float


class DividendBalanceResponse(BaseModel):
    trade_date: str
    positions: list[DividendPositionResponse]
    cash: float
    available_cash: float
    receivable: float
    tax_payable: float
    market_value: float
    nav: float


class DividendStatementResponse(BaseModel):
    currency: Literal["CNY"]
    policy: str
    events: list[DividendEventResponse]
    entries: list[DividendEntryResponse]
    balances: list[DividendBalanceResponse]
    # Reports saved before ETF share conversions existed hold none (#762).
    conversions: list[DividendConversionResponse] = []


class YearlyPerformanceResponse(BaseModel):
    """读取时按日历年度派生的表现行；与已保存产物同源，不在客户端重算."""

    year: int
    start_nav: float
    end_nav: float
    period_return_rate: float
    max_drawdown_rate: float
    trade_count: int
    total_fees: float

    model_config = ConfigDict(from_attributes=True)


class RetainedDelistedPositionResponse(BaseModel):
    instrument_id: int
    ticker: str
    delisted_on: str
    last_quote_date: str
    valuation_date: str
    quantity: int
    mark: float
    market_value: float
    source_snapshot_id: str


class DelistingValuationResponse(BaseModel):
    as_of: str
    policy: Literal["last_verified_mark"]
    retained_value: float
    nav_at_zero_residual: float
    holdings: list[RetainedDelistedPositionResponse]


class PaidRightsDecisionResponse(BaseModel):
    issue_id: str
    instrument_id: int
    record_date: str
    payment_date: str
    policy: Literal["subscribe", "decline"] | None
    stage: Literal["registered", "declined", "no_whole_shares", "paid", "allocated"]
    registered_quantity: int
    whole_share_quota: int
    subscription_price: float
    paid_cash: float
    allotted_quantity: int
    allocation_date: str | None
    sellable_on: str | None
    source_snapshot_ids: list[str]


class BacktestBenchmarkGapResponse(BaseModel):
    """Missing report-only index closes in the frozen account run."""

    benchmark_instrument_id: int = Field(gt=0)
    benchmark_code: str | None = Field(default=None, min_length=1)
    missing_dates: list[str] = Field(min_length=1)
    reason: Literal["missing_benchmark_close"]

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        if isinstance(data, Mapping):
            payload = dict(data)
        elif hasattr(data, "benchmark_id") or hasattr(data, "benchmark_instrument_id"):
            payload = {
                "benchmark_instrument_id": getattr(
                    data,
                    "benchmark_instrument_id",
                    getattr(data, "benchmark_id", None),
                ),
                "benchmark_code": getattr(
                    data, "benchmark_code", getattr(data, "benchmark_ticker", None)
                ),
                "missing_dates": list(getattr(data, "missing_dates", ())),
                "reason": getattr(data, "reason", None),
            }
        else:
            return data
        if "benchmark_instrument_id" not in payload and "benchmark_id" in payload:
            payload["benchmark_instrument_id"] = payload.pop("benchmark_id")
        if "benchmark_code" not in payload and "benchmark_ticker" in payload:
            payload["benchmark_code"] = payload.pop("benchmark_ticker")
        return payload


class BacktestRunCoverageResponse(BaseModel):
    """Archived request, execution window and last trustworthy account point."""

    requested_start_date: str | None = None
    requested_end_date: str | None = None
    effective_start_date: str | None = None
    effective_end_date: str | None = None
    actual_start_date: str | None = None
    actual_end_date: str | None = None
    planned_trading_days: int | None = None
    completed_trading_days: int | None = None
    planned_sessions: list[str] | None = None
    last_trusted_nav: float | None = None
    warmup_sessions: int | None = None
    warmup_start_date: str | None = None
    planned_decisions: int | None = None
    effective_decisions: int | None = None
    data_version_id: str | None = None
    information_cutoff: str | None = None
    discarded_sessions: list[str] | None = None
    terminal_status: str
    stop_reason: str | None = None
    limitations: list[str] = Field(default_factory=list)


class BacktestDecisionCoverageResponse(BaseModel):
    trade_date: str
    target_count: int
    requested_top_k: int | None = None
    ranked_count: int | None = None
    selected_count: int | None = None


class BacktestOrderExecutionGapResponse(BaseModel):
    trade_date: str
    order_id: str
    instrument_id: int
    reason: str
    can_retry: bool


class BacktestReportResponse(BaseModel):
    """回测报告响应 — 对应 backtest_report.json 的元数据结构."""

    studio_result: StrategyFullBacktestResponse | None = None
    run_id: str = Field(default="")
    period: dict[str, str] = Field(
        default_factory=dict, description="回测期间 {start, end}"
    )
    initial_cash: float = Field(default=0.0)
    final_nav: float = Field(default=0.0)
    coverage: BacktestRunCoverageResponse | None = None
    decision_coverage: list[BacktestDecisionCoverageResponse] | None = None
    order_execution_gaps: list[BacktestOrderExecutionGapResponse] | None = None
    skipped_sessions: list[str] | None = None
    benchmark_gap: BacktestBenchmarkGapResponse | None = None
    benchmark_status: Literal["complete", "unavailable", "not_configured"] | None = None
    benchmark_instrument_id: int | None = Field(default=None, gt=0)
    artifact_created_at: str | None = None
    delisting_valuation: DelistingValuationResponse | None = None
    paid_rights: list[PaidRightsDecisionResponse] | None = None
    dividend_statement: DividendStatementResponse | None = None
    fee_statement: FeeStatementResponse | None = Field(
        default=None, description="已保存的实际逐笔费用账单。旧报告缺失时不补算"
    )
    aggregated_trade_stats: AggregatedTradeStatsResponse | None = Field(
        default=None,
        description="汇总交易统计",
    )
    alpha_stats: AlphaStatsResponse | None = Field(
        default=None,
        description="绩效分析统计",
    )
    rebalance_freq: str = Field(
        default="", description="已保存的引擎频率。空值表示待核验"
    )
    engine_version: str | None = Field(
        default=None,
        description="产出本报告的回测引擎版本。0.1.0 按执行日收盘定量。自 0.2.0 "
        + "起按提交前可见的参考价定量。旧报告未记录时为空",
    )
    decision_dates: list[str] | None = Field(
        default=None, description="冻结日历计划的决策日"
    )
    strategy_decision_dates: list[str] | None = Field(
        default=None, description="本段实际生成策略目标的日期"
    )
    financial_coverage: list[BacktestFinancialCoverage] | None = None
    nav_series: list[float] | None = Field(
        default=None, description="NAV series (float list)"
    )
    yearly_performance: list[YearlyPerformanceResponse] | None = Field(
        default=None,
        description="按日历年度的派生表现汇总: 年度收益锚点(首年为报告 initial_cash、"
        + "其后为上一年末净值)与年末净值、年度收益、年内最大回撤、成交笔数与费用合计。"
        + "读取时从已保存产物派生且不落盘。报告路由恒返回列表: "
        + "产物缺失或无净值行时为空列表 []",
    )
    usage_context: BacktestUsageContextResponse | None = Field(
        default=None, description="用途与样本限制。旧报告缺失时按未认证展示"
    )
    strategy_promotion: dict[str, Any] | None = Field(
        default=None, description="原报告中的策略版本、来源身份及成本证据。不代表批准"
    )
    pit_policy: dict[str, Any] | None = Field(
        default=None, description="原报告时间守卫配置。不代表来源历史可得性认证"
    )
    tearsheet_analytics: TearsheetAnalyticsResponse | None = Field(
        default=None,
        description="扩展 Tearsheet 分析 (回撤/月度热图/滚动指标/市场状态/容量曲线)",
    )
    trial_count: int | None = Field(
        default=None, description="策略族累计尝试次数 (供 DSR 参考)"
    )
    dsr: float | None = Field(
        default=None, description="Deflated Sharpe Ratio 置信概率 [0, 1]"
    )
    pbo: float | None = Field(default=None, description="CSCV 过拟合概率 PBO [0, 1]")

    model_config = ConfigDict(strict=True, extra="allow")


__all__ = [
    "AggregatedTradeStatsResponse",
    "AlphaStatsResponse",
    "AuditRecordResponse",
    "BacktestReportResponse",
    "BacktestRunTriggerResponse",
    "BenchmarkNavResponse",
    "CancelRunResponse",
    "CostConfigRequest",
    "CreateBacktestRunRequest",
    "NavPointResponse",
    "RetryRunResponse",
    "RunResponse",
    "RunsQueryParams",
    "TradeResponse",
    "YearlyPerformanceResponse",
    "to_audit_record_response",
]


class _HistoricalSourceIdentity(BaseModel):
    """Retained identity and its actual local receipt."""

    dataset: str
    snapshot_id: str
    checksum: str
    received_at: str
    observed_at: str
    verified: bool
    model_config = ConfigDict(strict=True, extra="forbid")


class HistoricalSourceResponse(_HistoricalSourceIdentity):
    """Provider request window and retained payload evidence."""

    source: str
    request_start: str
    request_end: str
    rows: int
    canonical_checksum: str | None = None
    snapshot_layer: Literal["verified_empty_provider_observation"] | None = None
    source_ticker: str | None = None


class IssuerNoticeResponse(_HistoricalSourceIdentity):
    """Issuer disclosure with its own knowledge date and applicable terms."""

    source: Literal["cninfo:issuer-disclosure"]
    notice_url: str
    knowledge_date: str
    source_ticker: str | None = None
    treatment: str | None = None
    ex_date: str | None = None
    record_date: str | None = None
    provider_listing_date: str | None = None
    provider_share_ratio: float | None = None
    ordinary_holder_cash: float | None = None
    ordinary_holder_share_ratio: float | None = None
    reference_cash: float | None = None
    reference_share_ratio: float | None = None
    anchor_date: str | None = None
    anchor_close: float | None = None
    reference_close: float | None = None


class _LegacyPaidRightsSource(_HistoricalSourceIdentity):
    """An earlier retained dump receipt with no stored coverage metadata."""

    source: Literal["fuyao"]
    dataset: str = Field(pattern=r"^reconstructed_paid_rights$")


_HISTORICAL_SOURCES = TypeAdapter(
    list[HistoricalSourceResponse | IssuerNoticeResponse | _LegacyPaidRightsSource]
)


class DailyParticipationResponse(BaseModel):
    """Saved daily eligibility, with completed sessions explicitly distinguished."""

    instrument_id: int
    symbol: str
    trade_date: str
    status: Literal[
        "eligible",
        "outside_universe",
        "not_listed",
        "delisted",
        "warmup",
        "listing_rule_unavailable",
        "suspended",
        "zero_volume",
    ]
    warmup_available: int
    warmup_required: int
    evaluated: bool = False
    execution_rule: str | None = None
    missing_factors: str | None = None
    execution_gap: str | None = None
    model_config = ConfigDict(strict=True, extra="forbid")


class ParticipationSummaryResponse(BaseModel):
    """Small, immutable-file-bound request summary."""

    identity: str
    rows: int
    start_date: str | None
    end_date: str | None
    statuses: dict[str, int]
    model_config = ConfigDict(strict=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        if isinstance(data, Mapping):
            payload = dict(data)
        elif hasattr(data, "identity") and hasattr(data, "rows"):
            payload = {
                "identity": data.identity,
                "rows": data.rows,
                "start_date": getattr(data, "start_date", getattr(data, "start", None)),
                "end_date": getattr(data, "end_date", getattr(data, "end", None)),
                "statuses": dict(getattr(data, "statuses", {})),
            }
        else:
            return data
        if "start_date" not in payload and "start" in payload:
            payload["start_date"] = payload.pop("start")
        if "end_date" not in payload and "end" in payload:
            payload["end_date"] = payload.pop("end")
        return payload


class ParticipationPageResponse(BaseModel):
    """One explicit bounded page of a request's participation evidence."""

    identity: str
    total: int
    offset: int
    factor_candidates: int | None = None
    factor_available: int | None = None
    items: list[DailyParticipationResponse]
    model_config = ConfigDict(strict=True, extra="forbid")


class BacktestRequestResponse(BaseModel):
    """Saved request remains readable even when no report can be produced."""

    run_id: str
    purpose: Literal[
        "ordinary_backtest",
        "limited_historical_research",
        "strict_snapshot_replay",
        "unclassified",
    ]
    start_date: str | None = None
    end_date: str | None = None
    as_of_date: str | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] | None = None
    effective_start_date: str | None = None
    effective_end_date: str | None = None
    discarded_sessions: list[str] | None = None
    initial_cash: float | None = None
    universe: str = ""
    input_status: Literal["pending", "ready", "blocked", "restricted", "unrecorded"]
    frozen_at: str = ""
    data_version_id: str | None = None
    rerun_available: bool = False
    available_rerun_mode: Literal["reproduce", "modified_rerun"] | None = None
    rerun_reason: str = ""
    data_generation: int | None = None
    current_generation: int | None = None
    rerun_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    input_diff: dict[str, object] | None = None
    rebalance_freq: str | None = None
    decision_dates: list[str] = Field(default_factory=list)
    financial_coverage: list[BacktestFinancialCoverage] = Field(default_factory=list)
    reason: str = ""
    members: list[str] = Field(default_factory=list)
    sources: list[HistoricalSourceResponse] = Field(default_factory=list)
    issuer_notices: list[IssuerNoticeResponse] = Field(default_factory=list)
    participation_summary: ParticipationSummaryResponse | None = None
    limitations: list[str] = Field(default_factory=list)
    model_config = ConfigDict(strict=True, extra="forbid")

    @classmethod
    def from_saved_request(cls, request: dict[str, object]) -> BacktestRequestResponse:
        saved_sources = request["sources"]
        if isinstance(saved_sources, list):
            # Expose receipt fields while keeping recovery proof in the artifact.
            recovery_fields = {
                "suspension_valuation_recovered_dates",
                "suspension_valuation_factor_overlap",
            }
            saved_sources = [
                {key: value for key, value in row.items() if key not in recovery_fields}
                if isinstance(row, dict)
                and row.get("source") == "tushare"
                and row.get("dataset") == "adj_factor"
                else row
                for row in saved_sources
            ]
        sources = _HISTORICAL_SOURCES.validate_python(saved_sources)
        response = cls.model_validate(
            {
                **request,
                "sources": [
                    row for row in sources if isinstance(row, HistoricalSourceResponse)
                ],
                "issuer_notices": [
                    row for row in sources if isinstance(row, IssuerNoticeResponse)
                ],
            }
        )
        response.limitations[:0] = [
            f"配股快照 {row.snapshot_id} 的早期回执未记录覆盖区间和行数。"
            for row in sources
            if isinstance(row, _LegacyPaidRightsSource)
        ]
        return response
