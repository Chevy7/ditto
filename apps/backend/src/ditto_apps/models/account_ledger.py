"""Strict HTTP DTOs for the immutable MANUAL account ledger."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryPhase
from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "AccountCommandReceiptResponse",
    "AccountEventResponse",
    "AccountLedgerResponse",
    "AccountPerformanceSummaryResponse",
    "AccountResponse",
    "AccountRiskResponse",
    "AccountRiskSegmentResponse",
    "AccountSnapshotReconciliationResponse",
    "BrokerPositionSnapshotItem",
    "CashFlowDecompositionResponse",
    "CashSnapshotResponse",
    "CorrectManualEventRequest",
    "CreateManualAccountRequest",
    "CsvImportErrorRowResponse",
    "CsvImportResponse",
    "EndingPositionValuationResponse",
    "HistoryPointResponse",
    "HistoryQualityResponse",
    "HistorySegmentResponse",
    "ImportManualCsvRequest",
    "LedgerRevisionResponse",
    "LedgerView",
    "ManualAccountCatalogEntryResponse",
    "ManualAccountCatalogResponse",
    "ManualAttachmentResponse",
    "ManualEventRequest",
    "ManualHistoryQueryParams",
    "ManualHistoryResponse",
    "OnboardingCommitRequest",
    "OnboardingCommitResponse",
    "OnboardingLotErrorRowResponse",
    "OnboardingLotRequest",
    "OnboardingPreviewLotResponse",
    "OnboardingPreviewRequest",
    "OnboardingPreviewResponse",
    "PendingCorporateActionListResponse",
    "PendingCorporateActionResponse",
    "PortfolioPositionSnapshotResponse",
    "PortfolioSnapshotResponse",
    "PositionReconciliationDiffResponse",
    "PreviewReversalRequest",
    "PreviewStatementImportRequest",
    "ReconcileAccountSnapshotRequest",
    "ReconciliationAdjustmentDraftResponse",
    "ReversalPositionDeltaResponse",
    "ReversalPreviewResponse",
    "ReverseManualEventRequest",
    "SevenTermEquityConservationResponse",
    "StatementImportPreviewResponse",
    "StatementPreviewRowResponse",
    "UploadManualAttachmentRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid")
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)

type ManualBusinessEventType = Literal[
    "opening_cash",
    "opening_position",
    "buy",
    "sell",
    "deposit",
    "withdrawal",
    "fee",
    "tax",
    "interest",
    "dividend",
    "transfer_in",
    "transfer_out",
    "split",
    "merge",
    "other_corporate_action",
]
type AccountEventTypeResponse = Literal[
    "opening_cash",
    "opening_position",
    "buy",
    "sell",
    "deposit",
    "withdrawal",
    "fee",
    "tax",
    "interest",
    "dividend",
    "transfer_in",
    "transfer_out",
    "split",
    "merge",
    "other_corporate_action",
    "reversal",
    "correction",
]


class CreateManualAccountRequest(BaseModel):
    """Create one permanently MANUAL account identity."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    opened_at: datetime = Field(strict=False)
    currency: Literal["CNY"] = "CNY"


class RenameManualAccountRequest(BaseModel):
    """Update the display name of an existing MANUAL account."""

    model_config = _REQUEST_CONFIG

    name: str = Field(min_length=1, max_length=128)


class ManualEventRequest(BaseModel):
    """One business event; control events use dedicated endpoints."""

    model_config = _REQUEST_CONFIG
    expected_ledger_hash: str | None = Field(default=None, min_length=1)

    event_type: ManualBusinessEventType
    trade_date: date = Field(strict=False)
    settlement_date: date = Field(strict=False)
    actor: str = Field(min_length=1, max_length=256)
    instrument_id: InstrumentId | None = Field(default=None, gt=0)
    quantity: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    price: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    gross_amount: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    fees: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    tax: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    net_cash: Decimal | None = Field(default=None, strict=False)
    flow_position: Literal["start_of_day", "end_of_day", "intraday"] | None = None
    note: str = Field(default="", max_length=4000)
    attachment_refs: tuple[str, ...] = Field(default=(), strict=False)
    external_reference: str | None = Field(default=None, max_length=512)
    planned_entry: Decimal | None = Field(default=None, gt=0, strict=False)
    planned_stop: Decimal | None = Field(default=None, gt=0, strict=False)
    planned_target: Decimal | None = Field(default=None, gt=0, strict=False)
    risk_1r: Decimal | None = Field(default=None, gt=0, strict=False)
    tags: tuple[str, ...] | None = Field(default=None, strict=False)
    signal_id: str | None = Field(default=None, max_length=256)
    executed_at: str | None = Field(default=None, max_length=16)


class CorrectManualEventRequest(BaseModel):
    """Append a correction that replaces one prior business event."""

    model_config = _REQUEST_CONFIG
    expected_ledger_hash: str = Field(min_length=1)

    corrects_event_id: str = Field(min_length=1, max_length=256)
    replacement: ManualEventRequest


class ReverseManualEventRequest(BaseModel):
    """Append a zero-effect control event reversing one prior event."""

    model_config = _REQUEST_CONFIG
    expected_ledger_hash: str = Field(min_length=1)

    reverses_event_id: str = Field(min_length=1, max_length=256)
    trade_date: date = Field(strict=False)
    settlement_date: date = Field(strict=False)
    actor: str = Field(min_length=1, max_length=256)
    note: str = Field(default="", max_length=4000)


class AccountResponse(BaseModel):
    """Read-only account identity displayed on every account surface."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    kind: Literal["manual"]
    name: str
    opened_at: datetime
    currency: Literal["CNY"]


class ManualAccountCatalogEntryResponse(BaseModel):
    """One selectable MANUAL account identity."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["manual"]
    account_name: str
    opened_at: datetime
    currency: Literal["CNY"]


class ManualAccountCatalogResponse(BaseModel):
    """Every MANUAL account in deterministic id order."""

    model_config = _RESPONSE_CONFIG

    accounts: tuple[ManualAccountCatalogEntryResponse, ...]


class AccountEventResponse(BaseModel):
    """Canonical immutable event and its tamper-evident hash."""

    model_config = _RESPONSE_CONFIG

    event_id: str
    account_id: str
    account_kind: Literal["manual"]
    event_type: AccountEventTypeResponse
    trade_date: str
    settlement_date: str
    recorded_at: datetime
    idempotency_key: str
    actor: str
    source: Literal["manual_entry", "file_import"]
    instrument_id: InstrumentId | None
    currency: Literal["CNY"]
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    net_cash: Decimal
    flow_position: Literal["start_of_day", "end_of_day", "intraday"] | None = None
    note: str
    attachment_refs: tuple[str, ...]
    external_reference: str | None
    reverses_event_id: str | None
    corrects_event_id: str | None
    replacement_event_type: ManualBusinessEventType | None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    executed_at: str | None = None
    event_hash: str


class AccountCommandReceiptResponse(BaseModel):
    """Immutable account command receipt with replay status."""

    model_config = _RESPONSE_CONFIG

    account: AccountResponse
    status: Literal["created", "replayed"]
    event: AccountEventResponse | None


class CashSnapshotResponse(BaseModel):
    """Available, settled, and frozen CNY balances."""

    model_config = _RESPONSE_CONFIG

    available: Decimal
    settled: Decimal
    frozen: Decimal
    total: Decimal


class PortfolioPositionSnapshotResponse(BaseModel):
    """One rebuilt holding with settlement-aware availability."""

    model_config = _RESPONSE_CONFIG

    instrument_id: InstrumentId
    quantity: Decimal
    available_quantity: Decimal
    average_cost: Decimal
    last_price: Decimal
    market_value: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_fees: Decimal
    quote_date: str | None = None
    valuation_status: str | None = None
    reference_price: Decimal | None = None
    reference_quote_date: str | None = None


class PortfolioSnapshotResponse(BaseModel):
    """Full-replay portfolio projection at one explicit date."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: Literal["manual"]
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
    valuation_date: str | None = None
    missing_price_instruments: tuple[InstrumentId, ...] = ()


class CashFlowDecompositionResponse(BaseModel):
    """
    Cash-source decomposition of one exact ledger replay (票 771).

    External funding, standalone fee/tax events, interest/dividend income,
    and trade net cash are bucketed separately and tied out against the
    snapshot cash; investment P&L is intentionally not part of any bucket.
    """

    model_config = _RESPONSE_CONFIG

    opening_cash: Decimal
    external_inflows: Decimal
    external_outflows: Decimal
    fees: Decimal
    taxes: Decimal
    interest: Decimal
    dividends: Decimal
    trade_net_cash: Decimal
    security_transfer_count: int
    corporate_action_count: int
    derived_cash_total: Decimal
    snapshot_cash_total: Decimal
    reconciles: bool


class AccountLedgerResponse(BaseModel):
    """Account identity, visible immutable events, and rebuilt projection."""

    model_config = _RESPONSE_CONFIG

    account: AccountResponse
    events: tuple[AccountEventResponse, ...]
    snapshot: PortfolioSnapshotResponse
    cash_flow: CashFlowDecompositionResponse
    ledger_revision: LedgerRevisionResponse


class LedgerRevisionResponse(BaseModel):
    """Append-order prefix identity of the complete ledger stream."""

    model_config = _RESPONSE_CONFIG

    event_count: int
    ledger_hash: str


_QUERY_CONFIG = ConfigDict(extra="forbid")


class ManualHistoryQueryParams(BaseModel):
    """
    GET query identity for one exact MANUAL historical series.

    Query strings arrive as plain text, so coercion stays lax here; the
    application query still rejects every invalid identity fail-closed.
    """

    model_config = _QUERY_CONFIG

    start_date: date = Field(strict=False)
    end_date: date = Field(strict=False)
    as_of_date: date | None = Field(default=None, strict=False)
    phase: QueryPhase = "POST_CLOSE"
    data_version_ids: tuple[str, ...] = Field(min_length=1, strict=False)
    ledger_event_count: int = Field(ge=1, strict=False)
    ledger_hash: str = Field(min_length=1)


class HistoryQualityResponse(BaseModel):
    """One machine-readable quality or absence mark."""

    model_config = _RESPONSE_CONFIG

    code: str
    detail: str = ""


class HistoryPointResponse(BaseModel):
    """One dated valuation row; missing prices leave value gaps."""

    model_config = _RESPONSE_CONFIG

    on_date: str
    valuation_instant: str
    total_value: Decimal | None
    cash: Decimal | None
    external_flow: Decimal
    period_return: Decimal | None
    cumulative_return: Decimal | None
    segment_id: int | None
    price_time: str | None
    stale: bool
    source_snapshot_ids: tuple[str, ...]
    quality: tuple[HistoryQualityResponse, ...]


class HistorySegmentResponse(BaseModel):
    """One continuous positive-capital run with its own linked TWR."""

    model_config = _RESPONSE_CONFIG

    segment_id: int
    start_date: str
    end_date: str
    start_value: Decimal
    end_value: Decimal
    linked_return: Decimal | None
    closed_reason: Literal[
        "range_end",
        "loss_to_zero",
        "full_withdrawal",
        "valuation_gap",
        "negative_equity",
    ]
    quality: tuple[HistoryQualityResponse, ...]


class AccountRiskSegmentResponse(BaseModel):
    """Risk metrics for one segment; nulls mean not computable（票 777）."""

    model_config = _RESPONSE_CONFIG

    segment_id: int
    start_date: str
    end_date: str
    point_count: int
    chain_point_count: int
    return_count: int
    annualized_volatility: Decimal | None
    max_drawdown: Decimal | None
    max_drawdown_peak_date: str | None
    max_drawdown_trough_date: str | None
    window_return: Decimal | None


class AccountRiskResponse(BaseModel):
    """
    Honest risk summary derived from one history series（票 777）.

    Decimal metrics are fractions (0.05 = 5%). ``window_twr_reason`` names
    the blocker whenever ``window_twr`` is null; estimation-gap days are
    counted over the whole window and never smoothed over.
    """

    model_config = _RESPONSE_CONFIG

    risk_policy_version: str
    point_count: int
    valued_point_count: int
    gap_day_count: int
    gap_day_ratio: Decimal | None
    segment_count: int
    window_twr: Decimal | None
    window_twr_reason: str | None
    segments: tuple[AccountRiskSegmentResponse, ...]


class ManualHistoryResponse(BaseModel):
    """Complete replayable historical result for one MANUAL account."""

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


LedgerView = Literal["working", "historical"]


class PreviewReversalRequest(BaseModel):
    """Dry-run reversal impact request."""

    model_config = _REQUEST_CONFIG

    reverses_event_id: str = Field(min_length=1, max_length=256)
    as_of_date: date = Field(strict=False)
    phase: QueryPhase = "POST_CLOSE"
    ledger_view: LedgerView | None = None


class ReversalPositionDeltaResponse(BaseModel):
    """Per-instrument holding comparison before vs after reversing an event."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    before_quantity: Decimal
    after_quantity: Decimal
    delta_quantity: Decimal


class ReversalPreviewResponse(BaseModel):
    """Dry-run cash and position preview before appending a REVERSAL event."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    ledger_hash: str
    reverses_event_id: str
    as_of: str
    can_reverse: bool
    reason: str | None
    before_cash_available: Decimal
    after_cash_available: Decimal
    cash_delta: Decimal
    position_deltas: tuple[ReversalPositionDeltaResponse, ...]


class ImportManualCsvRequest(BaseModel):
    """Idempotent broker statement CSV/TSV/Tonghuashun import request."""

    model_config = _REQUEST_CONFIG
    expected_ledger_hash: str | None = Field(default=None, min_length=1)

    csv_text: str | None = Field(default=None, min_length=1, max_length=2_000_000)
    content_base64: str | None = Field(default=None, min_length=1, max_length=3_000_000)
    actor: str = Field(default="csv-import", min_length=1, max_length=256)
    batch_id: str | None = Field(default=None, min_length=1, max_length=128)
    parser_format: Literal[
        "auto",
        "ditto_csv",
        "tonghuashun",
        "eastmoney",
        "huatai",
        "citic",
        "cms",
    ] = "auto"
    merge_same_order: bool = True

    @model_validator(mode="after")
    def _validate_content(self) -> ImportManualCsvRequest:
        if self.csv_text is None and self.content_base64 is None:
            raise ValueError("either csv_text or content_base64 must be provided")
        return self


class PreviewStatementImportRequest(BaseModel):
    """Dry-run broker statement parsing & idempotent deduplication preview request."""

    model_config = _REQUEST_CONFIG

    csv_text: str | None = Field(default=None, min_length=1, max_length=2_000_000)
    content_base64: str | None = Field(default=None, min_length=1, max_length=3_000_000)
    actor: str = Field(default="csv-import", min_length=1, max_length=256)
    batch_id: str | None = Field(default=None, min_length=1, max_length=128)
    parser_format: Literal[
        "auto",
        "ditto_csv",
        "tonghuashun",
        "eastmoney",
        "huatai",
        "citic",
        "cms",
    ] = "auto"
    merge_same_order: bool = True

    @model_validator(mode="after")
    def _validate_content(self) -> PreviewStatementImportRequest:
        if self.csv_text is None and self.content_base64 is None:
            raise ValueError("either csv_text or content_base64 must be provided")
        return self


class CsvImportErrorRowResponse(BaseModel):
    """One rejected CSV/TSV statement row."""

    model_config = _RESPONSE_CONFIG

    row_number: int
    reason: str


class CsvImportResponse(BaseModel):
    """Summary of an idempotent broker statement CSV/TSV import."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    imported_count: int
    replayed_count: int
    failed_count: int
    event_ids: tuple[str, ...]
    errors: tuple[CsvImportErrorRowResponse, ...]
    parser_format_used: Literal["ditto_csv", "tonghuashun"] = "ditto_csv"
    broker_template: Literal[
        "ditto_csv",
        "tonghuashun",
        "eastmoney",
        "huatai",
        "citic",
        "cms",
    ] = "ditto_csv"
    detected_encoding: str = "utf-8"
    merged_order_groups: int = 0
    warnings: tuple[str, ...] = ()


class StatementPreviewRowResponse(BaseModel):
    """One parsed statement item preview with dedup status and merge metadata."""

    model_config = _RESPONSE_CONFIG

    row_numbers: tuple[int, ...]
    status: Literal["new", "duplicate", "conflict", "ambiguous_match"]
    event_type: str
    trade_date: str
    executed_at: str | None
    instrument_id: int | None
    raw_symbol: str | None
    raw_security_name: str | None
    raw_operation: str | None
    order_id: str | None
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    merged_fill_count: int
    business_fingerprint: str
    idempotency_key: str
    warnings: tuple[str, ...] = ()
    fee_diff_cny: Decimal | None = None
    matched_event_id: str | None = None


class StatementImportPreviewResponse(BaseModel):
    """Structured dry-run preview & diff warnings before committing statement import."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    ledger_hash: str
    parser_format_used: Literal["ditto_csv", "tonghuashun"]
    broker_template: Literal[
        "ditto_csv",
        "tonghuashun",
        "eastmoney",
        "huatai",
        "citic",
        "cms",
    ] = "ditto_csv"
    detected_encoding: str
    delimiter: str
    total_rows: int
    new_count: int
    duplicate_count: int
    conflict_count: int
    failed_count: int
    merged_order_groups: int
    can_commit: bool
    before_cash_available: Decimal
    after_cash_available: Decimal
    cash_delta: Decimal
    items: tuple[StatementPreviewRowResponse, ...]
    errors: tuple[CsvImportErrorRowResponse, ...]
    warnings: tuple[str, ...]
    ambiguous_count: int = 0


class UploadManualAttachmentRequest(BaseModel):
    """Safe local lightweight attachment upload (base64, max 5 MiB, whitelist only)."""

    model_config = _REQUEST_CONFIG

    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=7_000_000)
    existing_refs: tuple[str, ...] = Field(default=(), strict=False)


class ManualAttachmentResponse(BaseModel):
    """Persisted local attachment metadata (relative path only, zero SQLite Blob)."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    relative_path: str
    extension: str
    size_bytes: int
    sha256: str
    created_at: datetime


class BrokerPositionSnapshotItem(BaseModel):
    """One broker-reported holding line submitted for reconciliation."""

    model_config = _REQUEST_CONFIG

    ticker: str = Field(min_length=1, max_length=64)
    quantity: Decimal = Field(ge=0, strict=False)
    avg_cost: Decimal | None = Field(default=None, ge=0, strict=False)
    name: str | None = Field(default=None, max_length=128)


class ReconcileAccountSnapshotRequest(BaseModel):
    """Broker holdings & cash snapshot submitted for diffing against Ditto ledger."""

    model_config = _REQUEST_CONFIG

    as_of_date: date = Field(strict=False)
    phase: QueryPhase = "POST_CLOSE"
    broker_cash: Decimal = Field(ge=0, strict=False)
    broker_positions: tuple[BrokerPositionSnapshotItem, ...] = Field(
        default=(), strict=False
    )
    snapshot_text: str | None = Field(default=None, max_length=500_000)


class PositionReconciliationDiffResponse(BaseModel):
    """Per-security reconciliation result between Ditto ledger and broker snapshot."""

    model_config = _RESPONSE_CONFIG

    status: Literal[
        "matched",
        "qty_mismatch",
        "missing_in_ditto",
        "extra_in_ditto",
        "unresolved_symbol",
    ]
    instrument_id: int | None
    symbol: str
    name: str
    ditto_quantity: Decimal
    broker_quantity: Decimal
    delta_quantity: Decimal
    ditto_avg_cost: Decimal | None
    broker_avg_cost: Decimal | None


class ReconciliationAdjustmentDraftResponse(BaseModel):
    """One ready-to-commit adjustment event draft to close a reconciliation gap."""

    model_config = _RESPONSE_CONFIG

    draft_id: str
    category: Literal["cash", "position"]
    event_type: Literal[
        "deposit",
        "withdrawal",
        "dividend",
        "interest",
        "fee",
        "transfer_in",
        "transfer_out",
    ]
    trade_date: str
    settlement_date: str
    idempotency_key: str
    instrument_id: int | None
    symbol: str | None
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    flow_position: Literal["start_of_day", "end_of_day", "intraday"] | None
    note: str
    reason: str


class AccountSnapshotReconciliationResponse(BaseModel):
    """Structured reconciliation report between Ditto ledger and broker snapshot."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    ledger_hash: str
    as_of: str
    reconciled: bool
    ditto_cash_total: Decimal
    broker_cash: Decimal
    cash_delta: Decimal
    matched_count: int
    mismatch_count: int
    unresolved_count: int
    position_diffs: tuple[PositionReconciliationDiffResponse, ...]
    adjustment_drafts: tuple[ReconciliationAdjustmentDraftResponse, ...]
    warnings: tuple[str, ...]


class SevenTermEquityConservationResponse(BaseModel):
    """Exact 7-term Decimal equity conservation identity (residual == 0.00)."""

    model_config = _RESPONSE_CONFIG

    opening_as_of: str
    ending_as_of: str
    opening_equity: Decimal
    net_external_inflow: Decimal
    realized_price_pnl: Decimal
    unrealized_pnl_delta: Decimal
    pretax_cash_dividends: Decimal
    dividend_and_withholding_taxes: Decimal
    trading_fees_and_charges: Decimal
    ending_equity: Decimal
    expected_ending_equity: Decimal
    residual: Decimal
    is_reconciled: bool
    discrepancy_sources: tuple[str, ...] = ()
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    cash_reconciled: bool = True


class OnboardingLotRequest(BaseModel):
    """One pasted Day-0 holding lot submitted to the onboarding wizard."""

    model_config = _REQUEST_CONFIG

    row_index: int = Field(ge=0, strict=False)
    ticker: str = Field(max_length=64)
    shares: Decimal = Field(strict=False)
    unit_cost: Decimal = Field(strict=False)
    acquired_date: str | None = Field(default=None, max_length=16)
    holding_period_tier: Literal["lte_1m", "gt_1m_lte_1y", "gt_1y"] | None = None
    holding_tier_as_of_date: str | None = Field(default=None, max_length=16)
    cum_taxable_div_per_share: Decimal | None = Field(default=None, strict=False)
    dividend_basis_status: Literal["verified", "tier_only", "unknown"] | None = None
    market_price: Decimal | None = Field(default=None, strict=False)


class OnboardingPreviewRequest(BaseModel):
    """Zero-write Day-0 onboarding preview request."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    cutoff_date: str = Field(min_length=1, max_length=16)
    opening_cash: Decimal = Field(strict=False)
    lots: tuple[OnboardingLotRequest, ...] = Field(default=(), strict=False)
    currency: Literal["CNY"] = "CNY"


class OnboardingLotErrorRowResponse(BaseModel):
    """Per-row Day-0 validation error preserving sibling inputs."""

    model_config = _RESPONSE_CONFIG

    row_index: int | None
    field: str
    reason: str


class OnboardingPreviewLotResponse(BaseModel):
    """Validated preview projection of one Day-0 PositionLot."""

    model_config = _RESPONSE_CONFIG

    row_index: int
    instrument_id: int
    ticker: str
    shares: Decimal
    unit_cost: Decimal
    total_cost_cny: Decimal
    acquired_date: str | None
    holding_period_tier: str | None
    holding_tier_as_of_date: str | None
    cum_taxable_div_per_share: Decimal | None
    dividend_basis_status: str
    market_price: Decimal | None
    market_value_cny: Decimal | None


class OnboardingPreviewResponse(BaseModel):
    """Zero-write Day-0 onboarding preview payload and versioned digest."""

    model_config = _RESPONSE_CONFIG

    can_commit: bool
    preview_digest: str
    account_id: str
    name: str
    cutoff_date: str
    opening_cash: Decimal
    skip_opening_cash_event: bool
    total_shares: Decimal
    total_cost_cny: Decimal
    total_market_value_cny: Decimal | None
    estimated_equity_cny: Decimal | None
    valuation_complete: bool
    missing_quote_tickers: tuple[str, ...]
    lots: tuple[OnboardingPreviewLotResponse, ...]
    errors: tuple[OnboardingLotErrorRowResponse, ...]


class OnboardingCommitRequest(BaseModel):
    """Single-transaction atomic Day-0 onboarding commit request."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    cutoff_date: str = Field(min_length=1, max_length=16)
    opening_cash: Decimal = Field(strict=False)
    lots: tuple[OnboardingLotRequest, ...] = Field(default=(), strict=False)
    expected_preview_digest: str = Field(min_length=1, max_length=128)
    actor: str = Field(default="trader", min_length=1, max_length=64)
    currency: Literal["CNY"] = "CNY"


class OnboardingCommitResponse(BaseModel):
    """Receipt emitted after atomic Day-0 account onboarding or replay."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    name: str
    cutoff_date: str
    opening_cash: Decimal
    event_count: int
    lot_count: int
    skip_opening_cash_event: bool
    preview_digest: str
    replayed: bool


class EndingPositionValuationResponse(BaseModel):
    """End position value. Missing quote leaves market_value null and cost separate."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    close_date: date | None
    close_price: Decimal | None
    market_value: Decimal | None
    valuation_status: str = "missing_quote"
    reference_price: Decimal | None = None
    reference_quote_date: date | None = None
    cost_basis_value: Decimal | None = None


class AccountPerformanceSummaryResponse(BaseModel):
    """Dual return metrics (TWR + XIRR, 0..1) and 7-term equity conservation."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    valuation_end_date: date
    ending_ledger_hash: str
    ending_valuations: tuple[EndingPositionValuationResponse, ...]
    data_generation: int
    ledger_hash: str
    twr_rate: float | None = None
    mwr_xirr_rate: float | None = None
    conservation: SevenTermEquityConservationResponse
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    missing_opening_instruments: tuple[int, ...] = ()
    missing_ending_instruments: tuple[int, ...] = ()
    cash_reconciled: bool = True
    valuation_status: str = "complete"


class PendingCorporateActionResponse(BaseModel):
    """One unbooked Manual dividend, split, or FIFO dividend tax confirmation."""

    model_config = _RESPONSE_CONFIG

    action_id: str
    account_id: str
    ledger_hash: str
    account_name: str
    action_kind: Literal[
        "cash_dividend",
        "stock_distribution",
        "dividend_tax_withholding",
        "dividend_tax_manual_verify",
    ]
    instrument_id: int
    ticker: str
    instrument_name: str
    asset_class: Literal["stock", "etf", "cb"]
    event_date: date
    suggested_event_type: Literal["dividend", "split", "tax"]
    suggested_quantity: Decimal
    suggested_gross_amount: Decimal
    tax_rate: Decimal | None = None
    holding_period_bucket: Literal["le_1m", "gt_1m_le_1y", "gt_1y"] | None = None
    taxable_base_cny: Decimal | None = None
    idempotency_key: str
    explanation: str


class PendingCorporateActionListResponse(BaseModel):
    """Pending Manual dividend and FIFO dividend tax confirmations as of a date."""

    model_config = _RESPONSE_CONFIG

    as_of_date: date
    items: tuple[PendingCorporateActionResponse, ...]
