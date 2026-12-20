"""Strict HTTP DTOs for formal local paper trading."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Self

from ditto_application.contracts.paper import PaperExecutionInfo
from ditto_kernel.identity import InstrumentId
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ditto_apps.models.account_ledger import (
    AccountRiskResponse,
    CashSnapshotResponse,
    HistoryPointResponse,
    HistorySegmentResponse,
    LedgerRevisionResponse,
    PortfolioPositionSnapshotResponse,
)

__all__ = [
    "CreatePaperAccountRequest",
    "CreatePaperSessionRequest",
    "OperatePaperOrderRequest",
    "PaperAccountCatalogEntryResponse",
    "PaperAccountCatalogResponse",
    "PaperAccountLedgerResponse",
    "PaperAccountReceiptResponse",
    "PaperAutoFollowRequest",
    "PaperAutoFollowResponse",
    "PaperAutoFollowRunRequest",
    "PaperAutoFollowRunResponse",
    "PaperExecutionReceiptResponse",
    "PaperFillAssumptionRequest",
    "PaperHistoryQueryParams",
    "PaperHistoryResponse",
    "PaperInstrumentRulesRequest",
    "PaperMarketSnapshotRequest",
    "PaperReconciliationResponse",
    "PaperRecoverResponse",
    "PaperSessionCatalogEntryResponse",
    "PaperSessionCatalogResponse",
    "PaperSessionCommandResponse",
    "PaperSessionReadResponse",
    "PaperSignalSuggestionResponse",
    "PaperSignalSuggestionsResponse",
    "PausePaperSessionRequest",
    "ReconcilePaperSessionRequest",
    "RecoverPaperSessionRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class CreatePaperAccountRequest(BaseModel):
    """Create one permanently PAPER account with opening cash."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    opened_at: datetime = Field(strict=False)
    trade_date: date = Field(strict=False)
    initial_cash: Decimal = Field(gt=0, strict=False)
    idempotency_key: str = Field(min_length=1, max_length=256)
    currency: Literal["CNY"] = "CNY"


class CreatePaperSessionRequest(BaseModel):
    """Create and optionally start one paper session."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128)
    trade_date: date = Field(strict=False)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)
    start_immediately: bool = True

    @field_validator("strategy_id")
    @classmethod
    def _reject_governed_prefix(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # 受管会话身份只能由交接端点铸造（票 775 对抗轴）：自由文本
        # strategy_id 不得伪造 strategy:/etf-allocation: 保留前缀。
        for prefix in ("strategy:", "etf-allocation:"):
            if value.startswith(prefix):
                raise ValueError(
                    f"strategy_id 保留前缀 {prefix} 只能由合格交接链创建,"
                    + " 请使用其他标识"
                )
        return value


class PausePaperSessionRequest(BaseModel):
    """Pause a running paper session."""

    model_config = _REQUEST_CONFIG

    idempotency_key: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1, max_length=1000)


class ReconcilePaperSessionRequest(BaseModel):
    """Request one exact EOD reconciliation."""

    model_config = _REQUEST_CONFIG

    idempotency_key: str = Field(min_length=1, max_length=256)


class RecoverPaperSessionRequest(BaseModel):
    """Request repair of persisted fills missing ledger markers."""

    model_config = _REQUEST_CONFIG

    idempotency_key: str = Field(min_length=1, max_length=256)


class PaperMarketSnapshotRequest(BaseModel):
    """One market payload with explicit PIT provenance."""

    model_config = _REQUEST_CONFIG

    dataset_id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    source_snapshot_id: str = Field(min_length=1)
    observed_at: datetime = Field(strict=False)
    publication_cutoff: datetime = Field(strict=False)
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    prev_close: float = Field(gt=0)
    volume: float = Field(ge=0)
    amount: float = Field(ge=0)
    is_suspended: bool = False
    limit_up: float | None = Field(default=None, gt=0)
    limit_down: float | None = Field(default=None, gt=0)
    avg_volume_20d: float | None = Field(default=None, ge=0)
    vwap: float | None = Field(default=None, gt=0)


def _default_order_types_supported() -> list[Literal["market", "limit"]]:
    return ["market", "limit"]


class PaperInstrumentRulesRequest(BaseModel):
    """Exact static, trading, and fee rules used for one operation."""

    model_config = _REQUEST_CONFIG

    asset_class: str = Field(min_length=1)
    exchange: str = Field(min_length=1)
    tick_size: float = Field(gt=0)
    lot_size: int = Field(gt=0)
    board_segment: str = Field(min_length=1)
    settlement_cycle: int = Field(ge=0)
    commission_rate: float = Field(ge=0)
    min_commission: float = Field(ge=0)
    stamp_duty_rate: float = Field(ge=0)
    transfer_fee_rate: float = Field(ge=0)
    currency: Literal["CNY"] = "CNY"
    multiplier: float = Field(default=1.0, gt=0)
    lifecycle_state: str = "listed"
    price_limit_rate: float | None = Field(default=0.1, gt=0, le=1.0)
    order_types_supported: list[Literal["market", "limit"]] = Field(
        default_factory=_default_order_types_supported, min_length=1
    )
    max_limit_order_quantity: int | None = Field(default=None, gt=0)
    max_market_order_quantity: int | None = Field(default=None, gt=0)
    min_order_quantity: int = Field(default=1, gt=0)


class PaperFillAssumptionRequest(BaseModel):
    """Versioned price and slippage policy."""

    model_config = _REQUEST_CONFIG

    assumption_id: str = Field(min_length=1)
    version: int = Field(gt=0)
    reference_price_field: Literal["open", "close", "vwap"]
    slippage_bps: float = Field(ge=0)


class OperatePaperOrderRequest(BaseModel):
    """Complete deterministic order, market, rule, and assumption input."""

    model_config = _REQUEST_CONFIG

    idempotency_key: str = Field(min_length=1, max_length=256)
    order_id: str = Field(min_length=1, max_length=256)
    instrument_id: int = Field(gt=0)
    side: Literal["buy", "sell"]
    order_type: Literal["market", "limit"]
    quantity: int = Field(gt=0)
    price: float | None = Field(default=None, gt=0)
    trade_date: date = Field(strict=False)
    settlement_date: date = Field(strict=False)
    decision_at: datetime = Field(strict=False)
    execution_at: datetime = Field(strict=False)
    market: PaperMarketSnapshotRequest
    rules: PaperInstrumentRulesRequest
    assumption: PaperFillAssumptionRequest


class PaperAccountReceiptResponse(BaseModel):
    """PAPER account identity and opening event receipt."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["paper"]
    name: str
    status: Literal["created", "replayed"]
    opening_event_id: str | None


class PaperAccountIdentityResponse(BaseModel):
    """Read-only PAPER account identity."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["paper"] = Field(validation_alias="kind")
    name: str
    opened_at: datetime
    currency: Literal["CNY"]


class PaperAccountCatalogEntryResponse(BaseModel):
    """One selectable PAPER account identity with binding & session context."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["paper"]
    account_name: str
    opened_at: datetime
    currency: Literal["CNY"]
    bound_strategy_id: str | None = None
    bound_strategy_name: str | None = None
    auto_follow: bool = False
    price_mode: str | None = None
    latest_session_id: str | None = None
    latest_session_trade_date: str | None = None
    latest_session_status: str | None = None
    ledger_event_count: int = 0
    ledger_hash: str | None = None


class PaperAccountCatalogResponse(BaseModel):
    """Every PAPER account in deterministic id order."""

    model_config = _RESPONSE_CONFIG

    accounts: tuple[PaperAccountCatalogEntryResponse, ...]


class PaperLedgerEventResponse(BaseModel):
    """Immutable PAPER engine event and tamper-evident hash."""

    model_config = _RESPONSE_CONFIG

    event_id: str
    account_id: str
    account_kind: Literal["paper"]
    event_type: str
    trade_date: str
    settlement_date: str
    recorded_at: datetime
    idempotency_key: str
    actor: str
    source: Literal["paper_engine"]
    instrument_id: InstrumentId | None
    currency: Literal["CNY"]
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    net_cash: Decimal
    note: str
    external_reference: str | None
    event_hash: str


class PaperPortfolioSnapshotResponse(BaseModel):
    """Full replay of one PAPER account at an explicit date."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["paper"]
    as_of: str
    currency: Literal["CNY"]
    cash: CashSnapshotResponse
    positions: tuple[PortfolioPositionSnapshotResponse, ...]
    total_value: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_fees: Decimal
    event_count: int
    ledger_hash: str
    valuation_complete: bool


class PaperAccountLedgerResponse(BaseModel):
    """PAPER identity, events, and rebuilt projection."""

    model_config = _RESPONSE_CONFIG

    account: PaperAccountIdentityResponse
    events: tuple[PaperLedgerEventResponse, ...]
    snapshot: PaperPortfolioSnapshotResponse


class PaperSessionResponse(BaseModel):
    """Durable paper session state."""

    model_config = _RESPONSE_CONFIG

    session_id: str
    account_id: str
    strategy_id: str
    trade_date: str
    status: Literal["created", "running", "paused"]
    revision: int
    created_at: datetime
    updated_at: datetime
    pause_reason: str | None


class PaperSessionCatalogEntryResponse(BaseModel):
    """One selectable paper session bound to one PAPER account."""

    model_config = _RESPONSE_CONFIG

    session_id: str
    account_id: str
    strategy_id: str
    trade_date: str
    status: Literal["created", "running", "paused"]
    revision: int
    created_at: datetime
    updated_at: datetime


class PaperSessionCatalogResponse(BaseModel):
    """One account's paper sessions in deterministic trade-date order."""

    model_config = _RESPONSE_CONFIG

    sessions: tuple[PaperSessionCatalogEntryResponse, ...]


class PaperSessionCommandResponse(BaseModel):
    """Lifecycle command receipt."""

    model_config = _RESPONSE_CONFIG

    status: Literal["created", "replayed"]
    action: str
    session: PaperSessionResponse


class PaperFillResponse(BaseModel):
    """Simulated fill economics and evidence hashes."""

    model_config = _RESPONSE_CONFIG

    fill_id: str
    order_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    quantity: int
    trade_date: str
    settlement_date: str
    event_time: datetime
    reference_price: float
    fill_price: float
    slippage: float
    commission: float
    transfer_fee: float
    tax: float
    total_cost: float
    assumption_hash: str
    market_snapshot_hash: str
    market_lineage_hash: str


class PaperExecutionReceiptResponse(BaseModel):
    """Created or replayed execution with compact inspector evidence."""

    model_config = _RESPONSE_CONFIG

    status: Literal["created", "replayed"]
    execution_id: str
    idempotency_key: str
    request_hash: str
    order_id: str
    order_status: str
    reality_status: str
    reason: str | None
    # 逐单行情快照来源（票 local-005）：operator-snapshot=人工给定，
    # 其余=受管行情源标识；回执以事实回显请求 market.source。
    market_source: str
    fill: PaperFillResponse | None
    ledger_event_id: str | None

    @classmethod
    def from_info(
        cls,
        *,
        status: Literal["created", "replayed"],
        info: PaperExecutionInfo,
    ) -> Self:
        """Project a durable execution into the stable HTTP read model."""
        return cls(
            status=status,
            execution_id=info.execution_id,
            idempotency_key=info.idempotency_key,
            request_hash=info.request_hash,
            order_id=info.order_id,
            order_status=info.order_status,
            reality_status=info.reality_status,
            reason=info.reason,
            market_source=info.market_source,
            fill=(
                PaperFillResponse.model_validate(info.fill)
                if info.fill is not None
                else None
            ),
            ledger_event_id=info.ledger_event_id,
        )


class PaperReconciliationResponse(BaseModel):
    """End-of-day fill-to-ledger checksum."""

    model_config = _RESPONSE_CONFIG

    reconciliation_id: str
    session_id: str
    trade_date: str
    order_count: int
    fill_count: int
    ledger_fill_count: int
    balanced: bool
    checksum: str
    reconciled_at: datetime


class PaperSessionReadResponse(BaseModel):
    """Session, execution inspector rows, and latest reconciliation."""

    model_config = _RESPONSE_CONFIG

    session: PaperSessionResponse
    executions: tuple[PaperExecutionReceiptResponse, ...]
    latest_reconciliation: PaperReconciliationResponse | None


class PaperRecoverResponse(BaseModel):
    """Recovery entrypoint result."""

    model_config = _RESPONSE_CONFIG

    idempotency_key: str
    recovered_execution_count: int


class PaperSignalSuggestionResponse(BaseModel):
    """One replayed signal intent as an advisory order suggestion."""

    model_config = _RESPONSE_CONFIG

    intent_id: str
    instrument_id: int
    direction: str
    target_weight: float
    current_weight: float
    delta_weight: float
    rounded_quantity: int | None
    lot_size: int | None
    reference_price: float | None
    cash_impact: float | None
    sizing_readiness: str | None
    sizing_reason: str | None


class PaperSignalSuggestionsResponse(BaseModel):
    """Replayed suggestions with package evidence, or an honest empty state."""

    model_config = _RESPONSE_CONFIG

    session_id: str
    strategy_id: str
    version: int
    signal_date: str
    reason: Literal[
        "ok",
        "no_rebalance",
        "signal_package_absent",
        "package_integrity_invalid",
        "package_ambiguous",
    ]
    package_artifact_id: str | None
    package_checksum: str | None
    suggestions: tuple[PaperSignalSuggestionResponse, ...]


_QUERY_CONFIG = ConfigDict(extra="forbid")


class PaperHistoryQueryParams(BaseModel):
    """
    GET query identity for one exact PAPER historical series.

    Interactive callers may pass only ``start_date`` and ``end_date`` to let
    the query resolve the latest session, ledger revision, and Lake v2 version;
    explicit replay pins remain strictly fail-closed.
    """

    model_config = _QUERY_CONFIG

    start_date: date = Field(strict=False)
    end_date: date = Field(strict=False)
    session_id: str | None = Field(default=None, min_length=1)
    knowledge_cutoff: datetime | None = Field(default=None, strict=False)
    publication_cutoff: datetime | None = Field(default=None, strict=False)
    data_version_ids: tuple[str, ...] | None = Field(default=None, strict=False)
    ledger_event_count: int | None = Field(default=None, ge=1, strict=False)
    ledger_hash: str | None = Field(default=None, min_length=1)


class PaperHistoryResponse(BaseModel):
    """Complete replayable historical result for one session-bound PAPER account."""

    model_config = _RESPONSE_CONFIG

    data_version_ids: tuple[str, ...]
    data_limitations: tuple[str, ...]

    result_id: str
    account_id: str
    currency: Literal["CNY"]
    start_date: str
    end_date: str
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    source_snapshot_ids: tuple[str, ...]
    ledger_revision: LedgerRevisionResponse
    method: str
    valuation_policy_version: str
    points: tuple[HistoryPointResponse, ...]
    segments: tuple[HistorySegmentResponse, ...]
    risk: AccountRiskResponse


class PaperAutoFollowRequest(BaseModel):
    """Configure mechanical auto-follow binding for one PAPER account."""

    model_config = _REQUEST_CONFIG

    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    strategy_portfolio_id: str | None = Field(
        default=None, min_length=1, max_length=128
    )
    auto_follow: bool
    price_mode: Literal["next_open", "next_vwap"] = "next_open"
    slippage_bps: float = Field(default=2.0, ge=0.0, le=500.0)

    @model_validator(mode="after")
    def _require_target_binding(self) -> Self:
        if not self.strategy_id and not self.strategy_portfolio_id:
            raise ValueError(
                "either strategy_id or strategy_portfolio_id must be provided"
            )
        return self


class PaperAutoFollowResponse(BaseModel):
    """Current mechanical auto-follow binding for one PAPER account."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    strategy_id: str | None
    strategy_portfolio_id: str | None = None
    auto_follow: bool
    price_mode: Literal["next_open", "next_vwap"]
    slippage_bps: float
    updated_at: datetime | None


class PaperAutoFollowRunRequest(BaseModel):
    """Trigger mechanical auto-follow execution for one PAPER account on a date."""

    model_config = _REQUEST_CONFIG

    trade_date: date = Field(strict=False)


class PaperAutoFollowRunResponse(BaseModel):
    """Deterministic receipt of one PAPER mechanical auto-follow execution run."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    strategy_id: str
    trade_date: date
    session_id: str
    price_mode: Literal["next_open", "next_vwap"]
    filled_count: int
    deferred_count: int
    rejected_count: int
    skipped_reason: str | None
