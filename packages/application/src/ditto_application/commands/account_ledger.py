"""Account-ledger commands and idempotent MANUAL event orchestration."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Final, Literal, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from ditto_execution.statements import (
    BrokerTemplate,
    ParsedStatementEvent,
    ParsedStatementItem,
    StatementFormat,
    StatementParseResult,
    StatementParserFormat,
    StatementParseValidationError,
    SymbolResolver,
    parse_account_statement,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import CBProfileRow
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    AccountLedgerRevisionConflict,
    FlowPosition,
    create_account_event,
    ledger_hash,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    is_consolidated_manual_account_id,
    resolve_control_state,
)

from ditto_application.commands._cb_conversion import resolve_cb_conversion_items
from ditto_application.commands.account_reconciliation import (
    AccountSnapshotReconciliationResult,
    BrokerPositionSnapshotInput,
    InstrumentLabelLookup,
    ReconciliationLookups,
    reconcile_account_snapshot,
)
from ditto_application.contracts.attachment import AttachmentStorePort
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)

__all__ = [
    "AccountCommandReceipt",
    "CorrectManualEventCommand",
    "CreateAccountCommand",
    "CreateAccountHandler",
    "CsvImportErrorRow",
    "CsvImportResult",
    "ManualAccountCommandHandler",
    "ManualEventInput",
    "OnboardingCommitCommand",
    "OnboardingCommitResult",
    "OnboardingLotErrorRow",
    "OnboardingLotInput",
    "OnboardingPreviewCommand",
    "OnboardingPreviewLotView",
    "OnboardingPreviewResult",
    "RecordManualEventCommand",
    "ReverseManualEventCommand",
    "StatementImportPreviewResult",
    "StatementPreviewRow",
    "TradeEventTerms",
]

_MAX_ATTACHMENT_REFS: Final[int] = 3
_DRIVE_PREFIX_LEN: Final[int] = 2
_ALLOWED_ATTACHMENT_EXTS: Final[frozenset[str]] = frozenset(
    {"png", "jpg", "jpeg", "webp", "md"}
)
_LEGACY_EXTERNAL_REF_EXTS: Final[frozenset[str]] = frozenset({"pdf", "csv", "txt"})
_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")


class OnboardingPriceLookup(Protocol):
    """PIT-safe daily close lookup injected into onboarding previews."""

    def __call__(self, instrument_id: int, cutoff_dt: date) -> Decimal | None:
        """Return latest PIT-visible close <= cutoff_dt, or None when absent."""
        ...


def _coerce_instrument_id(value: InstrumentId | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise AppCommandError(f"invalid instrument_id: {value!r}") from exc


def _classify_attachment_ref(ref: str) -> bool:
    """Validate one ref and return True when it requires local snapshot store checks."""
    has_drive_prefix = (
        len(ref) >= _DRIVE_PREFIX_LEN and ref[0].isalpha() and ref[1] == ":"
    )
    if (
        not ref
        or ref != ref.strip()
        or "\\" in ref
        or "\x00" in ref
        or ref.startswith(("/", "~"))
        or has_drive_prefix
    ):
        raise AppCommandError(f"invalid attachment reference: {ref!r}")
    pure = PurePosixPath(ref)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise AppCommandError(f"unsafe attachment path: {ref!r}")
    ext = pure.suffix.lower().lstrip(".")
    if "/" not in ref:
        if "." not in ref:
            if any(ch.isspace() for ch in ref):
                raise AppCommandError(f"invalid attachment reference: {ref!r}")
            return False
        if ext in _LEGACY_EXTERNAL_REF_EXTS:
            return False
    if ext not in _ALLOWED_ATTACHMENT_EXTS:
        raise AppCommandError(f"unsupported attachment extension: {ext!r}")
    return True


@dataclass(frozen=True, kw_only=True)
class CreateAccountCommand:
    """Create one permanently typed portfolio/account identity."""

    account_id: str
    kind: AccountKind
    name: str
    opened_at: datetime
    currency: str = "CNY"

    @classmethod
    def manual(
        cls,
        *,
        account_id: str,
        name: str,
        opened_at: datetime,
        currency: str = "CNY",
    ) -> CreateAccountCommand:
        """Build the application-owned MANUAL account creation contract."""
        return cls(
            account_id=account_id,
            kind=AccountKind.MANUAL,
            name=name,
            opened_at=opened_at,
            currency=currency,
        )

    @classmethod
    def paper(
        cls,
        *,
        account_id: str,
        name: str,
        opened_at: datetime,
        currency: str = "CNY",
    ) -> CreateAccountCommand:
        """Build the application-owned PAPER account creation contract."""
        return cls(
            account_id=account_id,
            kind=AccountKind.PAPER,
            name=name,
            opened_at=opened_at,
            currency=currency,
        )


@dataclass(frozen=True, kw_only=True)
class TradeEventTerms:
    """Money-precise terms for one manually recorded trade."""

    quantity: Decimal
    price: Decimal
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    executed_at: str | None = None


@dataclass(frozen=True, kw_only=True)
class ManualEventInput:
    """User-authored business payload; immutable identity is host-derived."""

    event_type: AccountEventType
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    instrument_id: InstrumentId | None = None
    quantity: Decimal = Decimal("0")
    price: Decimal = Decimal("0")
    gross_amount: Decimal = Decimal("0")
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    net_cash: Decimal | None = None
    flow_position: FlowPosition | None = None
    note: str = ""
    attachment_refs: tuple[str, ...] = ()
    external_reference: str | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    executed_at: str | None = None
    source: AccountEventSource = AccountEventSource.MANUAL_ENTRY

    @staticmethod
    def parse_business_event_type(event_type: str) -> AccountEventType:
        """Parse one named business event without host capability imports."""
        try:
            resolved_type = AccountEventType(event_type)
        except ValueError as exc:
            raise AppCommandError(f"unknown account event type: {event_type}") from exc
        if resolved_type in {AccountEventType.CORRECTION, AccountEventType.REVERSAL}:
            raise AppCommandError("business event cannot be a control event")
        return resolved_type

    @staticmethod
    def parse_flow_position(value: str) -> FlowPosition:
        """Parse one declared external-flow position for hosts."""
        try:
            return FlowPosition(value)
        except ValueError as exc:
            raise AppCommandError(f"unknown flow position: {value}") from exc

    @classmethod
    def buy_or_sell(
        cls,
        *,
        side: Literal["buy", "sell"],
        trade_date: str,
        settlement_date: str,
        idempotency_key: str,
        actor: str,
        instrument_id: InstrumentId,
        terms: TradeEventTerms,
    ) -> ManualEventInput:
        """Build an explicit BUY or SELL input."""
        return cls(
            event_type=(
                AccountEventType.BUY if side == "buy" else AccountEventType.SELL
            ),
            trade_date=trade_date,
            settlement_date=settlement_date,
            idempotency_key=idempotency_key,
            actor=actor,
            instrument_id=instrument_id,
            quantity=terms.quantity,
            price=terms.price,
            fees=terms.fees,
            tax=terms.tax,
            executed_at=terms.executed_at,
        )

    @classmethod
    def cash(
        cls,
        *,
        event_type: Literal[
            "opening_cash",
            "deposit",
            "withdrawal",
            "fee",
            "tax",
            "interest",
        ],
        trade_date: str,
        settlement_date: str,
        idempotency_key: str,
        actor: str,
        amount: Decimal,
        flow_position: FlowPosition | None = None,
    ) -> ManualEventInput:
        """Build a cash-only manual event with an optional flow position."""
        return cls(
            event_type=AccountEventType(event_type),
            trade_date=trade_date,
            settlement_date=settlement_date,
            idempotency_key=idempotency_key,
            actor=actor,
            gross_amount=amount,
            flow_position=flow_position,
        )


@dataclass(frozen=True, kw_only=True)
class RecordManualEventCommand:
    """Append one MANUAL business event."""

    account_id: str
    event: ManualEventInput
    expected_ledger_hash: str | None = None


@dataclass(frozen=True, kw_only=True)
class CorrectManualEventCommand:
    """Append a correction that replaces one prior business event."""

    account_id: str
    corrects_event_id: str
    replacement: ManualEventInput
    expected_ledger_hash: str | None = None


@dataclass(frozen=True, kw_only=True)
class ReverseManualEventCommand:
    """Append a reversal of one prior event."""

    account_id: str
    reverses_event_id: str
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    note: str = ""
    expected_ledger_hash: str | None = None


@dataclass(frozen=True, kw_only=True)
class AccountCommandReceipt:
    """Immutable command receipt."""

    account: AccountDefinition
    status: Literal["created", "replayed"]
    event: AccountEvent | None = None


@dataclass(frozen=True, slots=True)
class CsvImportErrorRow:
    """One rejected CSV statement row with 1-based line number and reason."""

    row_number: int
    reason: str


@dataclass(frozen=True, slots=True)
class CsvImportResult:
    """Summary of an idempotent broker statement CSV/TSV import."""

    account_id: str
    imported_count: int
    replayed_count: int
    failed_count: int
    event_ids: tuple[str, ...]
    errors: tuple[CsvImportErrorRow, ...]
    parser_format_used: StatementFormat = "ditto_csv"
    broker_template: BrokerTemplate = "ditto_csv"
    detected_encoding: str = "utf-8"
    merged_order_groups: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StatementPreviewRow:
    """One parsed statement item preview with idempotent deduplication status."""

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


@dataclass(frozen=True, slots=True)
class StatementImportPreviewResult:
    """Dry-run diff preview before committing a broker statement import."""

    account_id: str
    ledger_hash: str
    parser_format_used: StatementFormat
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
    items: tuple[StatementPreviewRow, ...]
    errors: tuple[CsvImportErrorRow, ...]
    warnings: tuple[str, ...]
    broker_template: BrokerTemplate = "ditto_csv"
    ambiguous_count: int = 0


def _checked_revision(events: tuple[AccountEvent, ...], expected: str | None) -> str:
    revision = ledger_hash(events)
    if expected is not None and expected != revision:
        raise AppConflictError(
            "账本已更新。请重新核对后再提交", code="LEDGER_REVISION_CONFLICT"
        )
    return revision


def _reject_consolidated_write(account_id: str) -> None:
    if is_consolidated_manual_account_id(account_id):
        raise AppCommandError(
            "ALL_MANUAL is a virtual consolidated read-only view and cannot be mutated",
            details={
                "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                "account_id": account_id,
            },
        )


def _parsed_to_manual_input(ev: ParsedStatementEvent) -> ManualEventInput:
    return ManualEventInput(
        event_type=ev.event_type,
        trade_date=ev.trade_date,
        settlement_date=ev.settlement_date,
        idempotency_key=ev.idempotency_key,
        actor=ev.actor,
        source=ev.source,
        instrument_id=ev.instrument_id,
        quantity=ev.quantity,
        price=ev.price,
        gross_amount=ev.gross_amount,
        fees=ev.fees,
        tax=ev.tax,
        net_cash=ev.net_cash,
        flow_position=ev.flow_position,
        note=ev.note,
        external_reference=ev.external_reference,
        planned_entry=ev.planned_entry,
        planned_stop=ev.planned_stop,
        planned_target=ev.planned_target,
        risk_1r=ev.risk_1r,
        tags=ev.tags,
        signal_id=ev.signal_id,
        executed_at=ev.executed_at,
    )


class CreateAccountHandler:
    """Idempotently create immutable account identities."""

    def __init__(self, *, journal: AccountEventJournalPort) -> None:
        self._journal = journal

    def handle(self, command: CreateAccountCommand) -> AccountCommandReceipt:
        """Create an identity or return an exact replay receipt."""
        _reject_consolidated_write(command.account_id)
        try:
            requested = AccountDefinition(
                account_id=command.account_id,
                kind=command.kind,
                name=command.name,
                opened_at=command.opened_at,
                currency=command.currency,
            )
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc
        existing = self._journal.get_account(command.account_id)
        if existing is not None:
            if existing != requested:
                raise AppConflictError(
                    f"account immutable identity conflict: {command.account_id}"
                )
            return AccountCommandReceipt(account=existing, status="replayed")
        created = self._journal.create_account(requested)
        return AccountCommandReceipt(account=created, status="created")


class ManualAccountCommandHandler:
    """Record, correct, and reverse MANUAL events through the journal port."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        clock: Callable[[], datetime],
        rebuilder: AccountLedgerRebuilder | None = None,
        attachment_store: AttachmentStorePort | None = None,
        symbol_resolver: SymbolResolver | None = None,
        instrument_label_lookup: InstrumentLabelLookup | None = None,
        cb_profile_lookup: Callable[[int], CBProfileRow | None] | None = None,
        price_lookup: Callable[[int, date], Decimal | None] | None = None,
    ) -> None:
        self._journal = journal
        self._clock = clock
        self._rebuilder = rebuilder or AccountLedgerRebuilder()
        self._attachment_store = attachment_store
        self._symbol_resolver = symbol_resolver
        self._instrument_label_lookup = instrument_label_lookup
        self._cb_profile_lookup = cb_profile_lookup
        self._price_lookup = price_lookup

    def reconcile_snapshot(
        self,
        *,
        account_id: str,
        as_of: str,
        broker_cash: Decimal,
        broker_positions: Sequence[BrokerPositionSnapshotInput] = (),
        snapshot_text: str | None = None,
    ) -> AccountSnapshotReconciliationResult:
        """Compare broker holdings & cash snapshot against rebuilt ledger at as_of."""
        account = self._manual_account(account_id)
        stream = self._journal.list_events(account_id)
        snap = self._rebuilder.rebuild(
            account=account,
            events=stream,
            as_of=as_of,
        )
        return reconcile_account_snapshot(
            snapshot=snap,
            journal_revision=ledger_hash(stream),
            as_of=as_of,
            broker_cash=broker_cash,
            broker_positions=broker_positions,
            snapshot_text=snapshot_text,
            lookups=ReconciliationLookups(
                symbol_resolver=self._symbol_resolver,
                label_lookup=self._instrument_label_lookup,
            ),
        )

    def rename_account(self, *, account_id: str, name: str) -> AccountDefinition:
        """Rename a MANUAL account display label without mutating immutable events."""
        _reject_consolidated_write(account_id)
        _ = self._manual_account(account_id)
        cleaned = name.strip()
        if not cleaned:
            raise AppCommandError("account name must be non-empty")
        renamer = getattr(self._journal, "rename_account", None)
        if not callable(renamer):
            raise AppCommandError("configured account journal does not support rename")
        updated = renamer(account_id, cleaned)
        if not isinstance(updated, AccountDefinition):
            raise AppCommandError("unexpected rename_account return value")
        return updated

    def _resolve_onboarding_lot_instrument(
        self,
        lot: OnboardingLotInput,
        *,
        cutoff_dt: date | None,
    ) -> tuple[int | None, str, OnboardingLotErrorRow | None]:
        raw_ticker = lot.ticker.strip().upper()
        if not raw_ticker:
            return (
                None,
                raw_ticker,
                OnboardingLotErrorRow(
                    row_index=lot.row_index, field="ticker", reason="证券代码不能为空"
                ),
            )
        if self._symbol_resolver is None:
            return (
                None,
                raw_ticker,
                OnboardingLotErrorRow(
                    row_index=lot.row_index, field="ticker", reason="证券解析器未配置"
                ),
            )
        resolved = self._symbol_resolver(raw_ticker, cutoff_dt)
        if resolved is None:
            return (
                None,
                raw_ticker,
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="ticker",
                    reason=f"无法识别证券代码: {raw_ticker}",
                ),
            )
        instrument_id = _coerce_instrument_id(InstrumentId(resolved))
        if instrument_id is None:
            return (
                None,
                raw_ticker,
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="ticker",
                    reason=f"无法识别证券代码: {raw_ticker}",
                ),
            )
        resolved_ticker = raw_ticker
        if self._instrument_label_lookup is not None:
            label = self._instrument_label_lookup(InstrumentId(instrument_id))
            if label is not None and label[0].strip():
                resolved_ticker = label[0].strip().upper()
        return instrument_id, resolved_ticker, None

    @staticmethod
    def _validate_onboarding_lot_dates(
        lot: OnboardingLotInput,
        *,
        cutoff_dt: date | None,
    ) -> tuple[str | None, list[OnboardingLotErrorRow]]:
        errs: list[OnboardingLotErrorRow] = []
        acq_iso: str | None = None
        if lot.acquired_date is not None and lot.acquired_date.strip():
            acq_iso = lot.acquired_date.strip()
            try:
                if cutoff_dt is not None and date.fromisoformat(acq_iso) > cutoff_dt:
                    errs.append(
                        OnboardingLotErrorRow(
                            row_index=lot.row_index,
                            field="acquired_date",
                            reason=f"取得日 {acq_iso} 不能晚于对账单截止日",
                        )
                    )
            except ValueError:
                errs.append(
                    OnboardingLotErrorRow(
                        row_index=lot.row_index,
                        field="acquired_date",
                        reason=f"取得日格式无效: {acq_iso}",
                    )
                )
        if lot.holding_tier_as_of_date is not None and (
            lot.holding_tier_as_of_date.strip()
        ):
            tier_iso = lot.holding_tier_as_of_date.strip()
            try:
                if cutoff_dt is not None and date.fromisoformat(tier_iso) > cutoff_dt:
                    errs.append(
                        OnboardingLotErrorRow(
                            row_index=lot.row_index,
                            field="holding_tier_as_of_date",
                            reason=f"期限档位观察日 {tier_iso} 不能晚于对账单截止日",
                        )
                    )
            except ValueError:
                errs.append(
                    OnboardingLotErrorRow(
                        row_index=lot.row_index,
                        field="holding_tier_as_of_date",
                        reason="期限档位观察日格式无效",
                    )
                )
        return acq_iso, errs

    def _validate_onboarding_lot(
        self,
        lot: OnboardingLotInput,
        *,
        cutoff_dt: date | None,
    ) -> tuple[OnboardingPreviewLotView | None, tuple[OnboardingLotErrorRow, ...]]:
        row_errors: list[OnboardingLotErrorRow] = []
        instrument_id, resolved_ticker, ticker_err = (
            self._resolve_onboarding_lot_instrument(lot, cutoff_dt=cutoff_dt)
        )
        if ticker_err is not None:
            row_errors.append(ticker_err)
        if lot.shares <= Decimal("0"):
            row_errors.append(
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="shares",
                    reason="持仓股数必须大于 0",
                )
            )
        if lot.unit_cost < Decimal("0"):
            row_errors.append(
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="unit_cost",
                    reason="单位成本不能为负数",
                )
            )
        acq_iso, date_errs = self._validate_onboarding_lot_dates(
            lot, cutoff_dt=cutoff_dt
        )
        row_errors.extend(date_errs)
        if lot.cum_taxable_div_per_share is not None and (
            not lot.cum_taxable_div_per_share.is_finite()
            or lot.cum_taxable_div_per_share < Decimal("0")
        ):
            row_errors.append(
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="cum_taxable_div_per_share",
                    reason="累计应税分红不能为负数且须为有限数字",
                )
            )
        if lot.dividend_basis_status == "verified":
            if acq_iso is None and not any(
                e.field == "acquired_date" for e in date_errs
            ):
                row_errors.append(
                    OnboardingLotErrorRow(
                        row_index=lot.row_index,
                        field="acquired_date",
                        reason="已核实税基必须填写合法的真实取得日",
                    )
                )
            if lot.cum_taxable_div_per_share is None:
                row_errors.append(
                    OnboardingLotErrorRow(
                        row_index=lot.row_index,
                        field="cum_taxable_div_per_share",
                        reason=(
                            "已核实税基必须显式填写每股累计应税红利 (无未结分红请填 0)"
                        ),
                    )
                )
        basis_status = lot.dividend_basis_status or (
            "verified"
            if acq_iso is not None and lot.cum_taxable_div_per_share is not None
            else ("tier_only" if lot.holding_period_tier is not None else "unknown")
        )
        if basis_status == "tier_only" and lot.holding_period_tier is None:
            row_errors.append(
                OnboardingLotErrorRow(
                    row_index=lot.row_index,
                    field="holding_period_tier",
                    reason="仅期限档位状态必须选择持有期限档位",
                )
            )
        if row_errors or instrument_id is None:
            return None, tuple(row_errors)
        resolved_tier_as_of_date = (
            lot.holding_tier_as_of_date.strip()
            if lot.holding_tier_as_of_date and lot.holding_tier_as_of_date.strip()
            else (
                cutoff_dt.isoformat()
                if basis_status == "tier_only" and cutoff_dt is not None
                else None
            )
        )
        effective_price = lot.market_price
        if (
            effective_price is None
            and self._price_lookup is not None
            and cutoff_dt is not None
        ):
            effective_price = self._price_lookup(instrument_id, cutoff_dt)
        total_cost = (lot.shares * lot.unit_cost).quantize(Decimal("0.01"))
        mv = (
            (lot.shares * effective_price).quantize(Decimal("0.01"))
            if effective_price is not None and effective_price >= Decimal("0")
            else None
        )
        return (
            OnboardingPreviewLotView(
                row_index=lot.row_index,
                instrument_id=instrument_id,
                ticker=resolved_ticker,
                shares=lot.shares,
                unit_cost=lot.unit_cost,
                total_cost_cny=total_cost,
                acquired_date=acq_iso,
                holding_period_tier=lot.holding_period_tier,
                holding_tier_as_of_date=resolved_tier_as_of_date,
                cum_taxable_div_per_share=lot.cum_taxable_div_per_share,
                dividend_basis_status=basis_status,
                market_price=effective_price,
                market_value_cny=mv,
            ),
            (),
        )

    def preview_onboarding(
        self, command: OnboardingPreviewCommand
    ) -> OnboardingPreviewResult:
        """Zero-write Day-0 preview returning per-row validation and digest."""
        errors: list[OnboardingLotErrorRow] = []
        acct_id = command.account_id.strip()
        name = command.name.strip()
        if not acct_id or acct_id.upper() == "ALL_MANUAL":
            errors.append(
                OnboardingLotErrorRow(
                    row_index=None, field="account_id", reason="账户 ID 无效"
                )
            )
        if not name:
            errors.append(
                OnboardingLotErrorRow(
                    row_index=None, field="name", reason="账户名称不能为空"
                )
            )
        cutoff_dt: date | None
        try:
            cutoff_dt = date.fromisoformat(command.cutoff_date.strip())
        except ValueError:
            cutoff_dt = None
            errors.append(
                OnboardingLotErrorRow(
                    row_index=None,
                    field="cutoff_date",
                    reason="对账单截止日格式必须为 YYYY-MM-DD",
                )
            )
        if command.opening_cash < Decimal("0"):
            errors.append(
                OnboardingLotErrorRow(
                    row_index=None,
                    field="opening_cash",
                    reason="期初可用现金不能为负数",
                )
            )
        views: list[OnboardingPreviewLotView] = []
        for lot in command.lots:
            view, lot_errs = self._validate_onboarding_lot(lot, cutoff_dt=cutoff_dt)
            if view is not None:
                views.append(view)
            errors.extend(lot_errs)
        total_shares = sum((v.shares for v in views), Decimal("0"))
        total_cost = sum((v.total_cost_cny for v in views), Decimal("0.00"))
        missing_quotes = tuple(
            sorted({v.ticker for v in views if v.market_value_cny is None})
        )
        valuation_complete = len(missing_quotes) == 0
        total_mv: Decimal | None = (
            sum(
                (v.market_value_cny for v in views if v.market_value_cny is not None),
                Decimal("0.00"),
            )
            if valuation_complete
            else None
        )
        est_equity: Decimal | None = (
            (command.opening_cash + total_mv).quantize(Decimal("0.01"))
            if total_mv is not None and command.opening_cash >= Decimal("0")
            else None
        )
        digest = _compute_onboarding_digest(
            account_id=acct_id,
            name=name,
            cutoff_date=command.cutoff_date.strip(),
            opening_cash=command.opening_cash,
            lots=views,
        )
        return OnboardingPreviewResult(
            can_commit=len(errors) == 0,
            preview_digest=digest,
            account_id=acct_id,
            name=name,
            cutoff_date=command.cutoff_date.strip(),
            opening_cash=command.opening_cash,
            skip_opening_cash_event=(command.opening_cash == Decimal("0")),
            total_shares=total_shares,
            total_cost_cny=total_cost.quantize(Decimal("0.01")),
            total_market_value_cny=total_mv,
            estimated_equity_cny=est_equity,
            valuation_complete=valuation_complete,
            missing_quote_tickers=missing_quotes,
            lots=tuple(views),
            errors=tuple(errors),
        )

    def commit_onboarding(
        self, command: OnboardingCommitCommand
    ) -> OnboardingCommitResult:
        """Atomically create Manual account + Day-0 opening events in one tx."""
        preview = self.preview_onboarding(
            OnboardingPreviewCommand(
                account_id=command.account_id,
                name=command.name,
                cutoff_date=command.cutoff_date,
                opening_cash=command.opening_cash,
                lots=command.lots,
                currency=command.currency,
            )
        )
        if not preview.can_commit:
            detail = "; ".join(
                (
                    f"row {e.row_index} {e.field}: {e.reason}"
                    if e.row_index is not None
                    else f"account {e.field}: {e.reason}"
                )
                for e in preview.errors
            )
            raise AppCommandError(f"建账校验失败: {detail}")
        if preview.preview_digest != command.expected_preview_digest:
            raise AppConflictError(
                "建账预览已过期或被修改, 请重新核对预览后再确认入账",
                code="ONBOARDING_PREVIEW_STALE",
            )
        existing_acct = self._journal.get_account(preview.account_id)
        if existing_acct is not None:
            existing_events = self._journal.list_events(preview.account_id)
            idem_cash = f"{command.idempotency_key}:opening_cash"
            idem_lot0 = f"{command.idempotency_key}:lot:0"
            expected_count = (0 if preview.skip_opening_cash_event else 1) + len(
                preview.lots
            )
            same_identity = (
                existing_acct.name == preview.name
                and existing_acct.opened_at.astimezone(_SHANGHAI_TZ).date().isoformat()
                == preview.cutoff_date
                and len(existing_events) == expected_count
            )
            same_idempotency = any(
                ev.idempotency_key in {idem_cash, idem_lot0} for ev in existing_events
            )
            if same_identity and same_idempotency:
                return OnboardingCommitResult(
                    account_id=existing_acct.account_id,
                    name=existing_acct.name,
                    cutoff_date=preview.cutoff_date,
                    opening_cash=preview.opening_cash,
                    event_count=len(existing_events),
                    lot_count=sum(
                        1
                        for ev in existing_events
                        if ev.event_type is AccountEventType.OPENING_POSITION
                    ),
                    skip_opening_cash_event=preview.skip_opening_cash_event,
                    preview_digest=preview.preview_digest,
                    replayed=True,
                )
            raise AppConflictError(
                f"账户已存在: {preview.account_id}",
                code="ONBOARDING_ACCOUNT_EXISTS",
            )
        cutoff_dt = date.fromisoformat(preview.cutoff_date)
        opened_at = datetime(
            cutoff_dt.year, cutoff_dt.month, cutoff_dt.day, tzinfo=_SHANGHAI_TZ
        )
        account = AccountDefinition(
            account_id=preview.account_id,
            kind=AccountKind.MANUAL,
            name=preview.name,
            opened_at=opened_at,
            currency=command.currency,
        )
        now = self._clock()
        events: list[AccountEvent] = []
        if not preview.skip_opening_cash_event:
            idem_key = f"{command.idempotency_key}:opening_cash"
            events.append(
                create_account_event(
                    account=account,
                    draft=AccountEventDraft(
                        event_type=AccountEventType.OPENING_CASH,
                        event_id=_event_id(account.account_id, idem_key),
                        trade_date=preview.cutoff_date,
                        settlement_date=preview.cutoff_date,
                        recorded_at=now,
                        idempotency_key=idem_key,
                        actor=command.actor,
                        source=AccountEventSource.MANUAL_ENTRY,
                        currency=command.currency,
                        gross_amount=preview.opening_cash,
                        note="Day-0 存量账户期初可用现金",
                    ),
                )
            )
        for idx, lot in enumerate(preview.lots):
            idem_key = f"{command.idempotency_key}:lot:{idx}"
            events.append(
                create_account_event(
                    account=account,
                    draft=AccountEventDraft(
                        event_type=AccountEventType.OPENING_POSITION,
                        event_id=_event_id(account.account_id, idem_key),
                        trade_date=preview.cutoff_date,
                        settlement_date=preview.cutoff_date,
                        recorded_at=now,
                        idempotency_key=idem_key,
                        actor=command.actor,
                        source=AccountEventSource.MANUAL_ENTRY,
                        instrument_id=InstrumentId(lot.instrument_id),
                        ticker=lot.ticker,
                        currency=command.currency,
                        quantity=lot.shares,
                        price=lot.unit_cost,
                        gross_amount=lot.total_cost_cny,
                        note="Day-0 存量账户期初持仓批次",
                        acquired_date=lot.acquired_date,
                        holding_period_tier=lot.holding_period_tier,
                        holding_tier_as_of_date=lot.holding_tier_as_of_date,
                        cum_taxable_div_per_share=lot.cum_taxable_div_per_share,
                        dividend_basis_status=lot.dividend_basis_status,
                    ),
                )
            )
        if not isinstance(self._journal, _AtomicAccountJournalPort):
            raise AppCommandError("configured account journal lacks atomic onboarding")
        self._journal.create_account_with_events(account, tuple(events))
        return OnboardingCommitResult(
            account_id=account.account_id,
            name=account.name,
            cutoff_date=preview.cutoff_date,
            opening_cash=preview.opening_cash,
            event_count=len(events),
            lot_count=len(preview.lots),
            skip_opening_cash_event=preview.skip_opening_cash_event,
            preview_digest=preview.preview_digest,
            replayed=False,
        )

    def record(self, command: RecordManualEventCommand) -> AccountCommandReceipt:
        """Append one normal business event with exact idempotency."""
        if command.event.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            raise AppCommandError("record command accepts business events only")
        account = self._manual_account(command.account_id)
        return self._append(
            account=account,
            expected_ledger_hash=command.expected_ledger_hash,
            input_=command.event,
            event_type=command.event.event_type,
        )

    def correct(self, command: CorrectManualEventCommand) -> AccountCommandReceipt:
        """Append a correction while retaining the superseded event."""
        account = self._manual_account(command.account_id)
        target = self._journal.get_event(
            command.account_id,
            command.corrects_event_id,
        )
        if target is None:
            raise AppNotFoundError(f"event not found: {command.corrects_event_id}")
        if target.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            raise AppConflictError("correction target must be a business event")
        return self._append(
            account=account,
            expected_ledger_hash=command.expected_ledger_hash,
            input_=command.replacement,
            event_type=AccountEventType.CORRECTION,
            corrects_event_id=target.event_id,
            replacement_event_type=command.replacement.event_type,
        )

    def reverse(self, command: ReverseManualEventCommand) -> AccountCommandReceipt:
        """Append a reversal while retaining the referenced event."""
        account = self._manual_account(command.account_id)
        target = self._journal.get_event(
            command.account_id,
            command.reverses_event_id,
        )
        if target is None:
            raise AppNotFoundError(f"event not found: {command.reverses_event_id}")
        if command.trade_date < target.trade_date:
            raise AppCommandError(
                f"reversal trade_date {command.trade_date} cannot precede "
                + f"target trade_date {target.trade_date}"
            )
        input_ = ManualEventInput(
            event_type=AccountEventType.REVERSAL,
            trade_date=command.trade_date,
            settlement_date=command.settlement_date,
            idempotency_key=command.idempotency_key,
            actor=command.actor,
            note=command.note,
        )
        return self._append(
            account=account,
            expected_ledger_hash=command.expected_ledger_hash,
            input_=input_,
            event_type=AccountEventType.REVERSAL,
            reverses_event_id=target.event_id,
        )

    @staticmethod
    def _match_cross_channel_trade(
        candidate: AccountEvent,
        active_events: Sequence[AccountEvent],
    ) -> tuple[
        Literal["new", "duplicate", "conflict", "ambiguous_match"],
        AccountEvent | None,
        Decimal | None,
        str | None,
    ]:
        if candidate.event_type not in {AccountEventType.BUY, AccountEventType.SELL}:
            return "new", None, None, None
        cand_ext = (candidate.external_reference or "").strip()
        if cand_ext:
            for existing in active_events:
                if (existing.external_reference or "").strip() != cand_ext:
                    continue
                core_match = (
                    existing.event_type is candidate.event_type
                    and existing.trade_date == candidate.trade_date
                    and existing.instrument_id == candidate.instrument_id
                    and existing.quantity == candidate.quantity
                    and existing.price == candidate.price
                )
                fee_diff = (candidate.fees + candidate.tax) - (
                    existing.fees + existing.tax
                )
                if core_match:
                    warn = f"已按 external_reference={cand_ext} 跨渠道去重" + (
                        f" (税费差 {fee_diff:+.2f} CNY, 请核对)"
                        if fee_diff != Decimal("0")
                        else ""
                    )
                    return "duplicate", existing, fee_diff, warn
                return (
                    "conflict",
                    existing,
                    fee_diff,
                    f"external_reference={cand_ext} 与已有成交核心字段冲突",
                )
            return "new", None, None, None

        for existing in active_events:
            if existing.source is AccountEventSource.FILE_IMPORT:
                continue
            if (
                existing.event_type is candidate.event_type
                and existing.trade_date == candidate.trade_date
                and existing.instrument_id == candidate.instrument_id
                and existing.quantity == candidate.quantity
                and existing.price == candidate.price
            ):
                fee_diff = (candidate.fees + candidate.tax) - (
                    existing.fees + existing.tax
                )
                warn = (
                    f"疑似与已有非交割单成交 {existing.event_id} 重复 "
                    f"(缺少 external_reference, 税费差 {fee_diff:+.2f} CNY, "
                    "请人工确认)"
                )
                return "ambiguous_match", existing, fee_diff, warn
        return "new", None, None, None

    def _resolve_preview_dedup(
        self,
        *,
        ev: AccountEvent,
        existing: AccountEvent | None,
        idempotency_key: str,
        active_events: Sequence[AccountEvent],
        row_warnings: list[str],
    ) -> tuple[
        Literal["new", "duplicate", "conflict", "ambiguous_match"],
        AccountEvent | None,
        str | None,
        str | None,
        Decimal | None,
    ]:
        if existing is not None:
            if existing.event_hash == ev.event_hash:
                return "duplicate", None, None, existing.event_id, None
            conflict_msg = f"idempotency_key payload conflict: {idempotency_key}"
            row_warnings.append(conflict_msg)
            return "conflict", None, conflict_msg, existing.event_id, None

        opening_dates = [
            item.trade_date
            for item in active_events
            if item.event_type
            in {AccountEventType.OPENING_CASH, AccountEventType.OPENING_POSITION}
        ]
        if (
            opening_dates
            and ev.event_type
            not in {AccountEventType.OPENING_CASH, AccountEventType.OPENING_POSITION}
            and ev.trade_date <= max(opening_dates)
        ):
            cutoff_iso = max(opening_dates)
            row_warnings.append(
                f"期初截止日 {cutoff_iso} 及之前的记录已纳入期初持仓/现金, "
                "自动跳过避免重复入账"
            )
            return "duplicate", None, None, None, None

        cross_status, matched, fee_diff, cross_warn = self._match_cross_channel_trade(
            ev, active_events
        )
        if cross_warn is not None:
            row_warnings.append(cross_warn)
        conflict_msg = (
            cross_warn if cross_status in {"conflict", "ambiguous_match"} else None
        )
        new_ev = ev if cross_status == "new" else None
        matched_id = matched.event_id if matched is not None else None
        fee_diff_cny = fee_diff if matched is not None else None
        return cross_status, new_ev, conflict_msg, matched_id, fee_diff_cny

    def _evaluate_preview_item(
        self,
        *,
        account: AccountDefinition,
        item: ParsedStatementItem,
        now: datetime,
        existing: AccountEvent | None,
        active_events: Sequence[AccountEvent],
    ) -> tuple[
        StatementPreviewRow | None,
        AccountEvent | None,
        CsvImportErrorRow | None,
        str | None,
        str | None,
    ]:
        manual_inp = _parsed_to_manual_input(item.event)
        recorded_at = existing.recorded_at if existing is not None else now
        event_id = (
            existing.event_id
            if existing is not None
            else _event_id(account.account_id, manual_inp.idempotency_key)
        )
        try:
            if existing is None and manual_inp.executed_at is not None:
                _validate_executed_at_clock(
                    trade_date=manual_inp.trade_date,
                    executed_at=manual_inp.executed_at,
                    now=now,
                    event_type=manual_inp.event_type,
                )
            resolved_ts_code: str | None = None
            if (
                existing is not None
                and existing.instrument_id == manual_inp.instrument_id
            ):
                resolved_ts_code = existing.ticker
            elif (
                manual_inp.instrument_id is not None
                and self._instrument_label_lookup is not None
            ):
                label = self._instrument_label_lookup(manual_inp.instrument_id)
                if label is not None and label[0].strip():
                    resolved_ts_code = label[0].strip().upper()
            ev = create_account_event(
                account=account,
                draft=_event_draft(
                    input_=manual_inp,
                    event_type=manual_inp.event_type,
                    event_id=event_id,
                    recorded_at=recorded_at,
                    control_refs=(None, None, None),
                    ticker=resolved_ts_code,
                ),
            )
        except (AppCommandError, AccountLedgerError, ValueError) as exc:
            err = CsvImportErrorRow(row_number=item.row_numbers[0], reason=str(exc))
            return None, None, err, None, None

        row_warnings = list(item.warnings)
        row_status, new_ev, conflict_msg, matched_event_id, fee_diff_cny = (
            self._resolve_preview_dedup(
                ev=ev,
                existing=existing,
                idempotency_key=manual_inp.idempotency_key,
                active_events=active_events,
                row_warnings=row_warnings,
            )
        )

        preview_row = StatementPreviewRow(
            row_numbers=item.row_numbers,
            status=row_status,
            event_type=manual_inp.event_type.value,
            trade_date=manual_inp.trade_date,
            executed_at=manual_inp.executed_at,
            instrument_id=_coerce_instrument_id(manual_inp.instrument_id),
            raw_symbol=item.raw_symbol,
            raw_security_name=item.raw_security_name,
            raw_operation=item.raw_operation,
            order_id=item.order_id,
            quantity=ev.quantity,
            price=ev.price,
            gross_amount=ev.gross_amount,
            fees=ev.fees,
            tax=ev.tax,
            merged_fill_count=item.merged_fill_count,
            business_fingerprint=item.business_fingerprint,
            idempotency_key=manual_inp.idempotency_key,
            warnings=tuple(row_warnings),
            fee_diff_cny=fee_diff_cny,
            matched_event_id=matched_event_id,
        )
        return preview_row, new_ev, None, conflict_msg, matched_event_id

    def preview_statement_import(
        self,
        *,
        account_id: str,
        raw_content: bytes | str,
        actor: str,
        batch_idempotency_key: str | None = None,
        parser_format: StatementParserFormat = "auto",
        merge_same_order: bool = True,
    ) -> StatementImportPreviewResult:
        """Dry-run statement parsing, dedup classification, and ledger rebuild."""
        account = self._manual_account(account_id)
        raw_bytes = (
            raw_content
            if isinstance(raw_content, bytes)
            else raw_content.lstrip("\ufeff").strip().encode("utf-8")
        )
        if not raw_bytes:
            raise AppCommandError("statement payload must be non-empty")
        resolved_batch_key = (
            batch_idempotency_key.strip()
            if batch_idempotency_key is not None and batch_idempotency_key.strip()
            else f"csv:{sha256(raw_bytes).hexdigest()[:16]}"
        )
        try:
            parsed = parse_account_statement(
                raw_content,
                parser_format=parser_format,
                actor=actor,
                batch_key=resolved_batch_key,
                account_id=account.account_id,
                symbol_resolver=self._symbol_resolver,
                merge_same_order=merge_same_order,
            )
        except StatementParseValidationError as exc:
            raise AppCommandError(str(exc)) from exc

        existing_events = self._journal.list_events(account_id)
        committed = {event.idempotency_key: event for event in existing_events}
        resolved_items, cb_errors = resolve_cb_conversion_items(
            account_id=account.account_id,
            items=parsed.items,
            committed=committed,
            cb_profile_lookup=self._cb_profile_lookup,
        )
        now = self._clock()
        base_as_of = (
            max(ev.trade_date for ev in existing_events)
            if existing_events
            else (
                max(it.event.trade_date for it in resolved_items)
                if resolved_items
                else now.date().isoformat()
            )
        )
        before_snap = self._rebuilder.rebuild(
            account=account,
            events=existing_events,
            as_of=base_as_of,
        )

        preview_rows: list[StatementPreviewRow] = []
        errors: list[CsvImportErrorRow] = [
            CsvImportErrorRow(row_number=e.row_number, reason=e.reason)
            for e in parsed.errors
        ]
        errors.extend(
            CsvImportErrorRow(row_number=rn, reason=msg) for rn, msg in cb_errors
        )
        suppressed, _replaced = resolve_control_state(existing_events)
        active_events = tuple(
            ev for ev in existing_events if ev.event_id not in suppressed
        )
        warnings = list(parsed.warnings)
        candidate_new_events: list[AccountEvent] = []
        counts = {"new": 0, "duplicate": 0, "conflict": 0, "ambiguous_match": 0}

        for item in resolved_items:
            p_row, new_ev, err_row, conflict_msg, _matched_id = (
                self._evaluate_preview_item(
                    account=account,
                    item=item,
                    existing=committed.get(item.event.idempotency_key),
                    now=now,
                    active_events=active_events,
                )
            )
            if err_row is not None:
                errors.append(err_row)
                continue
            if p_row is not None:
                preview_rows.append(p_row)
                counts[p_row.status] += 1
            if new_ev is not None:
                candidate_new_events.append(new_ev)
            if conflict_msg is not None:
                warnings.append(conflict_msg)

        after_cash = before_snap.cash.available
        rebuild_ok = True
        if candidate_new_events:
            try:
                after_snap = self._validate_append(
                    account, existing_events, tuple(candidate_new_events)
                )
                after_cash = after_snap.cash.available
            except AccountLedgerError as exc:
                rebuild_ok = False
                warnings.append(f"账本预演校验失败: {exc}")

        can_commit = (
            rebuild_ok
            and counts["conflict"] == 0
            and counts["ambiguous_match"] == 0
            and len(errors) == 0
        )
        return StatementImportPreviewResult(
            ledger_hash=ledger_hash(existing_events),
            account_id=account_id,
            parser_format_used=parsed.parser_name,
            broker_template=parsed.broker_template,
            detected_encoding=parsed.detected_encoding,
            delimiter=parsed.delimiter,
            total_rows=parsed.total_rows,
            new_count=counts["new"],
            duplicate_count=counts["duplicate"],
            conflict_count=counts["conflict"],
            failed_count=len(errors),
            merged_order_groups=parsed.merged_order_groups,
            can_commit=can_commit,
            before_cash_available=before_snap.cash.available,
            after_cash_available=after_cash,
            cash_delta=after_cash - before_snap.cash.available,
            items=tuple(preview_rows),
            errors=tuple(errors),
            warnings=tuple(dict.fromkeys(warnings)),
            ambiguous_count=counts["ambiguous_match"],
        )

    def import_csv(
        self,
        *,
        account_id: str,
        csv_text: str = "",
        actor: str,
        batch_idempotency_key: str | None = None,
        parser_format: StatementParserFormat = "auto",
        merge_same_order: bool = True,
        raw_bytes: bytes | None = None,
        expected_ledger_hash: str | None = None,
    ) -> CsvImportResult:
        """Import broker statement CSV/TSV rows into the MANUAL journal idempotently."""
        account = self._manual_account(account_id)
        raw_input, resolved_batch_key = self._prepare_import_input(
            csv_text=csv_text,
            raw_bytes=raw_bytes,
            batch_idempotency_key=batch_idempotency_key,
        )
        try:
            parsed = parse_account_statement(
                raw_input,
                parser_format=parser_format,
                actor=actor,
                batch_key=resolved_batch_key,
                account_id=account.account_id,
                symbol_resolver=self._symbol_resolver,
                merge_same_order=merge_same_order,
            )
        except StatementParseValidationError as exc:
            raise AppCommandError(str(exc)) from exc
        # Validate the entire chronologically sorted batch before committing any row
        # so reverse-ordered or partially invalid files never leave partial writes.
        existing_events = self._journal.list_events(account_id)
        candidate_new_events, replayed_event_ids, errors = self._validate_import_batch(
            account=account,
            existing_events=existing_events,
            parsed=parsed,
        )
        if errors:
            return CsvImportResult(
                account_id=account_id,
                imported_count=0,
                replayed_count=0,
                failed_count=len(errors),
                event_ids=(),
                errors=tuple(errors),
                parser_format_used=parsed.parser_name,
                broker_template=parsed.broker_template,
                detected_encoding=parsed.detected_encoding,
                merged_order_groups=parsed.merged_order_groups,
                warnings=parsed.warnings,
            )

        if candidate_new_events:
            revision = _checked_revision(existing_events, expected_ledger_hash)
            try:
                self._journal.append_manual_if_revision(
                    tuple(candidate_new_events),
                    expected_ledger_hash=revision,
                )
            except AccountLedgerRevisionConflict as exc:
                raise AppConflictError(
                    "account ledger changed, preview the statement again"
                ) from exc
        committed_ids = [
            *replayed_event_ids,
            *(event.event_id for event in candidate_new_events),
        ]
        return CsvImportResult(
            account_id=account_id,
            imported_count=len(candidate_new_events),
            replayed_count=len(replayed_event_ids),
            failed_count=0,
            event_ids=tuple(committed_ids),
            errors=(),
            parser_format_used=parsed.parser_name,
            broker_template=parsed.broker_template,
            detected_encoding=parsed.detected_encoding,
            merged_order_groups=parsed.merged_order_groups,
            warnings=parsed.warnings,
        )

    @staticmethod
    def _prepare_import_input(
        *,
        csv_text: str,
        raw_bytes: bytes | None,
        batch_idempotency_key: str | None,
    ) -> tuple[bytes | str, str]:
        if raw_bytes is not None:
            raw_input: bytes | str = raw_bytes
            hash_basis = raw_bytes
        else:
            normalized = csv_text.lstrip("\ufeff").strip()
            if not normalized:
                raise AppCommandError("csv_text must be non-empty")
            raw_input = normalized
            hash_basis = normalized.encode("utf-8")
        resolved_batch_key = (
            batch_idempotency_key.strip()
            if batch_idempotency_key is not None and batch_idempotency_key.strip()
            else f"csv:{sha256(hash_basis).hexdigest()[:16]}"
        )
        return raw_input, resolved_batch_key

    def _validate_import_batch(
        self,
        *,
        account: AccountDefinition,
        parsed: StatementParseResult,
        existing_events: tuple[AccountEvent, ...],
    ) -> tuple[list[AccountEvent], list[str], list[CsvImportErrorRow]]:
        now = self._clock()
        committed = {event.idempotency_key: event for event in existing_events}
        resolved_items, cb_errors = resolve_cb_conversion_items(
            account_id=account.account_id,
            items=parsed.items,
            committed=committed,
            cb_profile_lookup=self._cb_profile_lookup,
        )
        errors: list[CsvImportErrorRow] = [
            CsvImportErrorRow(row_number=e.row_number, reason=e.reason)
            for e in parsed.errors
        ]
        errors.extend(
            CsvImportErrorRow(row_number=rn, reason=msg) for rn, msg in cb_errors
        )
        candidate_new_events: list[AccountEvent] = []
        replayed_event_ids: list[str] = []
        seen_in_batch: dict[str, AccountEvent] = {}
        suppressed, _replaced = resolve_control_state(existing_events)
        active_events = tuple(
            ev for ev in existing_events if ev.event_id not in suppressed
        )

        for item in resolved_items:
            p_row, new_ev, err_row, conflict_msg, matched_id = (
                self._evaluate_preview_item(
                    account=account,
                    item=item,
                    existing=committed.get(item.event.idempotency_key),
                    now=now,
                    active_events=active_events,
                )
            )
            if err_row is not None:
                errors.append(err_row)
                continue
            if conflict_msg is not None or (
                p_row is not None and p_row.status in {"conflict", "ambiguous_match"}
            ):
                errors.append(
                    CsvImportErrorRow(
                        row_number=item.row_numbers[0],
                        reason=conflict_msg or "idempotency_key payload conflict",
                    )
                )
                continue
            if p_row is not None and p_row.status == "duplicate":
                # Rows absorbed into Day-0 have no event of their own.
                if matched_id is not None:
                    replayed_event_ids.append(matched_id)
                continue
            if new_ev is None:
                continue
            prior = seen_in_batch.get(new_ev.idempotency_key)
            if prior is None:
                seen_in_batch[new_ev.idempotency_key] = new_ev
                candidate_new_events.append(new_ev)
            elif prior.event_hash != new_ev.event_hash:
                errors.append(
                    CsvImportErrorRow(
                        row_number=item.row_numbers[0],
                        reason=(
                            f"idempotency_key payload conflict: "
                            f"{new_ev.idempotency_key}"
                        ),
                    )
                )
            else:
                replayed_event_ids.append(prior.event_id)

        if candidate_new_events and not errors:
            try:
                self._validate_append(
                    account, existing_events, tuple(candidate_new_events)
                )
            except AccountLedgerError as exc:
                errors.append(
                    CsvImportErrorRow(
                        row_number=parsed.items[0].row_numbers[0], reason=str(exc)
                    )
                )
        return candidate_new_events, replayed_event_ids, errors

    def _manual_account(self, account_id: str) -> AccountDefinition:
        _reject_consolidated_write(account_id)
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        if account.kind is not AccountKind.MANUAL:
            raise AppConflictError(f"account is not a MANUAL account: {account_id}")
        return account

    def _validate_attachment_refs(self, refs: tuple[str, ...]) -> None:
        if not refs:
            return
        if len(refs) > _MAX_ATTACHMENT_REFS:
            raise AppCommandError(
                f"at most {_MAX_ATTACHMENT_REFS} snapshots are allowed per trade"
            )
        local_snapshot_refs = [ref for ref in refs if _classify_attachment_ref(ref)]
        if local_snapshot_refs and self._attachment_store is not None:
            try:
                self._attachment_store.validate_refs(local_snapshot_refs)
            except ValueError as exc:
                raise AppCommandError(str(exc)) from exc

    def _append(
        self,
        *,
        account: AccountDefinition,
        input_: ManualEventInput,
        event_type: AccountEventType,
        expected_ledger_hash: str | None,
        reverses_event_id: str | None = None,
        corrects_event_id: str | None = None,
        replacement_event_type: AccountEventType | None = None,
    ) -> AccountCommandReceipt:
        # A revision race permits one fresh validation, never an unconditional retry.
        retried = False
        while True:
            prefix = self._journal.list_events(account.account_id)
            existing = next(
                (
                    item
                    for item in prefix
                    if item.idempotency_key == input_.idempotency_key
                ),
                None,
            )
            event = self._manual_event(
                account=account,
                existing=existing,
                input_=input_,
                event_type=event_type,
                reverses_event_id=reverses_event_id,
                corrects_event_id=corrects_event_id,
                replacement_event_type=replacement_event_type,
            )
            if existing is not None:
                return AccountCommandReceipt(
                    account=account, event=event, status="replayed"
                )
            revision = _checked_revision(prefix, expected_ledger_hash)
            self._validate_attachment_refs(input_.attachment_refs)
            if corrects_event_id is not None or reverses_event_id is not None:
                suppressed, replaced = resolve_control_state(prefix)
                if corrects_event_id in suppressed:
                    raise AppConflictError(
                        "correction target is already corrected or reversed: "
                        f"{corrects_event_id}"
                    )
                if (
                    reverses_event_id in suppressed
                    and reverses_event_id not in replaced
                ):
                    raise AppConflictError(
                        f"reversal target is already reversed: {reverses_event_id}"
                    )
            try:
                self._validate_append(account, prefix, (event,))
                self._journal.append_manual_if_revision(
                    (event,), expected_ledger_hash=revision
                )
            except AccountLedgerRevisionConflict as exc:
                if not retried:
                    retried = True
                    continue
                raise AppConflictError(
                    "account ledger changed, reconcile before retrying"
                ) from exc
            except AccountLedgerError as exc:
                raise AppCommandError(str(exc)) from exc
            return AccountCommandReceipt(account=account, event=event, status="created")

    def _validate_append(
        self,
        account: AccountDefinition,
        prefix: tuple[AccountEvent, ...],
        additions: tuple[AccountEvent, ...],
    ) -> PortfolioSnapshot:
        events = (*prefix, *additions)
        first = min(event.trade_date for event in additions)
        latest = max(event.trade_date for event in events)
        # A backdated debit may not borrow later funding. In an ordered batch
        # sales also have to pass at their own date, before later settlements.
        cutoffs = {event.trade_date for event in prefix if event.trade_date > first}
        if cutoffs:
            cutoffs.update(event.trade_date for event in additions)
        elif any(e.settlement_date > e.trade_date for e in events):
            cutoffs.update(
                e.trade_date
                for e in additions
                if e.event_type
                in {
                    AccountEventType.SELL,
                    AccountEventType.TRANSFER_OUT,
                    AccountEventType.MERGE,
                    AccountEventType.OTHER_CORPORATE_ACTION,
                }
            )
        for as_of in sorted(cutoffs - {latest}):
            self._rebuilder.rebuild(account=account, events=events, as_of=as_of)
        return self._rebuilder.rebuild(account=account, events=events, as_of=latest)

    def _manual_event(
        self,
        *,
        account: AccountDefinition,
        input_: ManualEventInput,
        existing: AccountEvent | None,
        event_type: AccountEventType,
        reverses_event_id: str | None,
        corrects_event_id: str | None,
        replacement_event_type: AccountEventType | None,
    ) -> AccountEvent:
        now = self._clock()
        if existing is None and input_.executed_at is not None:
            _validate_executed_at_clock(
                trade_date=input_.trade_date,
                executed_at=input_.executed_at,
                now=now,
                event_type=replacement_event_type or input_.event_type,
            )
        recorded_at = existing.recorded_at if existing is not None else now
        event_id = (
            existing.event_id
            if existing is not None
            else _event_id(account.account_id, input_.idempotency_key)
        )
        try:
            resolved_ts_code: str | None = None
            if existing is not None and existing.instrument_id == input_.instrument_id:
                resolved_ts_code = existing.ticker
            elif (
                input_.instrument_id is not None
                and self._instrument_label_lookup is not None
            ):
                label = self._instrument_label_lookup(input_.instrument_id)
                if label is not None and label[0].strip():
                    resolved_ts_code = label[0].strip().upper()
            event = create_account_event(
                account=account,
                draft=_event_draft(
                    input_=input_,
                    event_type=event_type,
                    event_id=event_id,
                    recorded_at=recorded_at,
                    control_refs=(
                        reverses_event_id,
                        corrects_event_id,
                        replacement_event_type,
                    ),
                    ticker=resolved_ts_code,
                ),
            )
            if existing is not None:
                if existing.event_hash != event.event_hash:
                    raise AppConflictError("idempotency_key payload conflict")
                return existing
            return event
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc


def _event_draft(
    *,
    input_: ManualEventInput,
    event_type: AccountEventType,
    event_id: str,
    recorded_at: datetime,
    control_refs: tuple[str | None, str | None, AccountEventType | None],
    ticker: str | None = None,
) -> AccountEventDraft:
    reverses_event_id, corrects_event_id, replacement_event_type = control_refs
    return AccountEventDraft(
        event_type=event_type,
        event_id=event_id,
        trade_date=input_.trade_date,
        settlement_date=input_.settlement_date,
        recorded_at=recorded_at,
        idempotency_key=input_.idempotency_key,
        actor=input_.actor,
        source=input_.source,
        instrument_id=input_.instrument_id,
        ticker=ticker,
        quantity=input_.quantity,
        price=input_.price,
        gross_amount=input_.gross_amount,
        fees=input_.fees,
        tax=input_.tax,
        net_cash=input_.net_cash,
        flow_position=input_.flow_position,
        note=input_.note,
        attachment_refs=input_.attachment_refs,
        external_reference=input_.external_reference,
        reverses_event_id=reverses_event_id,
        corrects_event_id=corrects_event_id,
        replacement_event_type=replacement_event_type,
        planned_entry=input_.planned_entry,
        planned_stop=input_.planned_stop,
        planned_target=input_.planned_target,
        risk_1r=input_.risk_1r,
        tags=input_.tags,
        signal_id=input_.signal_id,
        executed_at=input_.executed_at,
    )


def _validate_executed_at_clock(
    *,
    trade_date: str,
    executed_at: str,
    now: datetime,
    event_type: AccountEventType | None = None,
) -> None:
    """Reject out-of-hours trade timestamps and future execution timestamps in CST."""
    cleaned = executed_at.strip()
    try:
        parsed_time = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise AppCommandError("executed_at must be HH:MM:SS") from exc
    if len(cleaned) != len("09:30:00"):
        raise AppCommandError("executed_at must be HH:MM:SS")
    try:
        trade_day = date.fromisoformat(trade_date)
    except ValueError as exc:
        raise AppCommandError("trade_date must be YYYY-MM-DD") from exc
    now_cst = now.astimezone(_SHANGHAI_TZ)
    today_cst = now_cst.date()
    normalized_ts = parsed_time.strftime("%H:%M:%S")
    # Bank-to-securities transfers / dividends can legitimately occur outside exchange
    # trading hours (e.g. 09:00:00), whereas BUY/SELL fills must lie in 09:15-15:00 CST.
    is_trade_fill = event_type is None or event_type in {
        AccountEventType.BUY,
        AccountEventType.SELL,
    }
    if is_trade_fill and (parsed_time < time(9, 15, 0) or parsed_time > time(15, 0, 0)):
        raise AppCommandError(
            f"executed_at {normalized_ts} must fall within A-share trading hours "
            + "09:15:00-15:00:00 CST"
        )
    if trade_day > today_cst or (
        trade_day == today_cst and normalized_ts > now_cst.strftime("%H:%M:%S")
    ):
        raise AppCommandError(
            f"executed_at {normalized_ts} cannot be in the future "
            + f"for {trade_date} (now CST {now_cst.strftime('%H:%M:%S')})"
        )


def _event_id(account_id: str, idempotency_key: str) -> str:
    digest = sha256(f"{account_id}\x00{idempotency_key}".encode()).hexdigest()
    return f"account-event:{digest[:32]}"


@dataclass(frozen=True, kw_only=True)
class OnboardingLotInput:
    """One pasted Day-0 holding lot submitted to the 3-step onboarding wizard."""

    row_index: int
    ticker: str
    shares: Decimal
    unit_cost: Decimal
    acquired_date: str | None = None
    holding_period_tier: Literal["lte_1m", "gt_1m_lte_1y", "gt_1y"] | None = None
    holding_tier_as_of_date: str | None = None
    cum_taxable_div_per_share: Decimal | None = None
    dividend_basis_status: Literal["verified", "tier_only", "unknown"] | None = None
    market_price: Decimal | None = None


@runtime_checkable
class _AtomicAccountJournalPort(Protocol):
    def create_account_with_events(
        self,
        account: AccountDefinition,
        events: Sequence[AccountEvent],
    ) -> None: ...


@dataclass(frozen=True, kw_only=True)
class OnboardingLotErrorRow:
    """Per-row validation error preserving all other user-entered onboarding rows."""

    row_index: int | None
    field: str
    reason: str


@dataclass(frozen=True, kw_only=True)
class OnboardingPreviewLotView:
    """Validated preview projection for one Day-0 PositionLot."""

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


@dataclass(frozen=True, kw_only=True)
class OnboardingPreviewCommand:
    """Zero-write Day-0 onboarding preview input."""

    account_id: str
    name: str
    cutoff_date: str
    opening_cash: Decimal
    lots: tuple[OnboardingLotInput, ...]
    currency: Literal["CNY"] = "CNY"


@dataclass(frozen=True, kw_only=True)
class OnboardingPreviewResult:
    """Zero-write Day-0 onboarding preview output with versioned digest."""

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
    lots: tuple[OnboardingPreviewLotView, ...]
    errors: tuple[OnboardingLotErrorRow, ...]


@dataclass(frozen=True, kw_only=True)
class OnboardingCommitCommand:
    """Single-transaction atomic Day-0 onboarding commit input."""

    account_id: str
    name: str
    cutoff_date: str
    opening_cash: Decimal
    lots: tuple[OnboardingLotInput, ...]
    expected_preview_digest: str
    idempotency_key: str
    actor: str
    currency: Literal["CNY"] = "CNY"


@dataclass(frozen=True, kw_only=True)
class OnboardingCommitResult:
    """Receipt emitted after atomic Day-0 onboarding commit or idempotent replay."""

    account_id: str
    name: str
    cutoff_date: str
    opening_cash: Decimal
    event_count: int
    lot_count: int
    skip_opening_cash_event: bool
    preview_digest: str
    replayed: bool


def _compute_onboarding_digest(
    *,
    account_id: str,
    name: str,
    cutoff_date: str,
    opening_cash: Decimal,
    lots: Sequence[OnboardingPreviewLotView],
) -> str:
    canonical_rows = [
        {
            "row_index": lot.row_index,
            "instrument_id": lot.instrument_id,
            "ticker": lot.ticker,
            "shares": format(lot.shares, "f"),
            "unit_cost": format(lot.unit_cost, "f"),
            "acquired_date": lot.acquired_date,
            "holding_period_tier": lot.holding_period_tier,
            "holding_tier_as_of_date": lot.holding_tier_as_of_date,
            "cum_taxable_div_per_share": (
                format(lot.cum_taxable_div_per_share, "f")
                if lot.cum_taxable_div_per_share is not None
                else None
            ),
            "dividend_basis_status": lot.dividend_basis_status,
            "market_price": (
                format(lot.market_price, "f") if lot.market_price is not None else None
            ),
        }
        for lot in lots
    ]
    raw = json.dumps(
        {
            "account_id": account_id.strip(),
            "name": name.strip(),
            "cutoff_date": cutoff_date.strip(),
            "opening_cash": format(opening_cash, "f"),
            "lots": canonical_rows,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"onboard-preview:sha256:{sha256(raw).hexdigest()}"
