"""Immutable MANUAL account journal HTTP routes."""

from __future__ import annotations

import asyncio
import base64
import binascii
from datetime import date, datetime
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.account_ledger import (
    CorrectManualEventCommand,
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
    ReverseManualEventCommand,
)
from ditto_application.commands.account_reconciliation import (
    BrokerPositionSnapshotInput,
)
from ditto_application.commands.manual_attachments import (
    ManualAttachmentCommandHandler,
    UploadManualAttachmentCommand,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.queries.account_catalog import ListManualAccountsQuery
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.dividend_actions import AccountTrustQueryService
from ditto_application.queries.portfolio_history import (
    AccountHistoryRequest,
    GetManualHistoryQuery,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.api.query_clock import (
    IdempotencyKeyHeader,
    OptionalIdempotencyKeyHeader,
    clock_daily_end_bound,
    clock_to_shanghai_cutoff,
)
from ditto_apps.models.account_ledger import (
    AccountCommandReceiptResponse,
    AccountLedgerResponse,
    AccountPerformanceSummaryResponse,
    AccountResponse,
    AccountSnapshotReconciliationResponse,
    CorrectManualEventRequest,
    CreateManualAccountRequest,
    CsvImportResponse,
    ImportManualCsvRequest,
    ManualAccountCatalogResponse,
    ManualAttachmentResponse,
    ManualEventRequest,
    ManualHistoryQueryParams,
    ManualHistoryResponse,
    PendingCorporateActionListResponse,
    PendingCorporateActionResponse,
    PreviewReversalRequest,
    PreviewStatementImportRequest,
    ReconcileAccountSnapshotRequest,
    RenameManualAccountRequest,
    ReversalPreviewResponse,
    ReverseManualEventRequest,
    StatementImportPreviewResponse,
    UploadManualAttachmentRequest,
)
from ditto_apps.models.common import APIResponse

router = APIRouter(prefix="/portfolio/accounts", tags=["portfolio"])


def _decode_statement_payload(
    *,
    csv_text: str | None,
    content_base64: str | None,
) -> tuple[str, bytes | None]:
    if content_base64 is not None:
        try:
            raw_bytes = base64.b64decode(content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise UnprocessableEntityError(
                "content_base64 is not valid base64",
                error_code="ACCOUNT_LEDGER_COMMAND_INVALID",
            ) from exc
        return "", raw_bytes
    if csv_text is None:
        raise UnprocessableEntityError(
            "either csv_text or content_base64 must be provided",
            error_code="ACCOUNT_LEDGER_COMMAND_INVALID",
        )
    return csv_text, None


def _raise_command_error(exc: AppCommandError) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        raise ConflictError(str(exc), error_code="ACCOUNT_LEDGER_CONFLICT") from exc
    raise UnprocessableEntityError(
        str(exc),
        error_code=str(exc.details.get("code", "ACCOUNT_LEDGER_COMMAND_INVALID")),
    ) from exc


def _raise_query_error(exc: AppQueryError) -> Never:
    code = str(exc.details.get("code", "ACCOUNT_LEDGER_QUERY_INVALID"))
    if code == "ACCOUNT_NOT_FOUND":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


def _event_input(
    body: ManualEventRequest,
    *,
    idempotency_key: str,
) -> ManualEventInput:
    return ManualEventInput(
        event_type=ManualEventInput.parse_business_event_type(body.event_type),
        trade_date=body.trade_date.isoformat(),
        settlement_date=body.settlement_date.isoformat(),
        idempotency_key=idempotency_key,
        actor=body.actor,
        instrument_id=body.instrument_id,
        quantity=body.quantity,
        price=body.price,
        gross_amount=body.gross_amount,
        fees=body.fees,
        tax=body.tax,
        net_cash=body.net_cash,
        flow_position=(
            ManualEventInput.parse_flow_position(body.flow_position)
            if body.flow_position
            else None
        ),
        note=body.note,
        attachment_refs=body.attachment_refs,
        external_reference=body.external_reference,
        planned_entry=body.planned_entry,
        planned_stop=body.planned_stop,
        planned_target=body.planned_target,
        risk_1r=body.risk_1r,
        tags=body.tags or (),
        signal_id=body.signal_id,
        executed_at=body.executed_at,
    )


@router.post(
    "",
    response_model=APIResponse[AccountCommandReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_create_account",
)
@inject
async def create_manual_account(
    body: CreateManualAccountRequest,
    handler: Annotated[CreateAccountHandler, FromComponent()],
) -> APIResponse[AccountCommandReceiptResponse]:
    """Create or exactly replay one permanently MANUAL account identity."""
    try:
        receipt = await asyncio.to_thread(
            handler.handle,
            CreateAccountCommand.manual(
                account_id=body.account_id,
                name=body.name,
                opened_at=body.opened_at,
                currency=body.currency,
            ),
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=AccountCommandReceiptResponse.model_validate(receipt))


@router.patch(
    "/{account_id}",
    response_model=APIResponse[AccountResponse],
    operation_id="portfolio_rename_account",
)
@inject
async def rename_manual_account(
    body: RenameManualAccountRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[AccountResponse]:
    """Rename display name of an existing MANUAL account without altering events."""
    try:
        updated = await asyncio.to_thread(
            handler.rename_account,
            account_id=account_id,
            name=body.name,
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=AccountResponse.model_validate(updated))


@router.get(
    "",
    response_model=APIResponse[ManualAccountCatalogResponse],
    operation_id="portfolio_list_accounts",
)
@inject
async def list_manual_accounts(
    query: Annotated[ListManualAccountsQuery, FromComponent()],
    include_consolidated: Annotated[bool, Query()] = False,
) -> APIResponse[ManualAccountCatalogResponse]:
    """List MANUAL accounts in deterministic id order (optionally with ALL_MANUAL)."""
    accounts = await asyncio.to_thread(
        query.list,
        include_consolidated=include_consolidated,
    )
    return APIResponse(
        data=ManualAccountCatalogResponse.model_validate({"accounts": accounts}),
        read_semantics="latest_available",
    )


@router.post(
    "/{account_id}/events",
    response_model=APIResponse[AccountCommandReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_record_account_event",
)
@inject
async def record_manual_event(
    body: ManualEventRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[AccountCommandReceiptResponse]:
    """Append one immutable MANUAL account business event."""
    try:
        receipt = await asyncio.to_thread(
            handler.record,
            RecordManualEventCommand(
                account_id=account_id,
                event=_event_input(body, idempotency_key=idempotency_key),
            ),
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=AccountCommandReceiptResponse.model_validate(receipt))


@router.post(
    "/{account_id}/corrections",
    response_model=APIResponse[AccountCommandReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_correct_account_event",
)
@inject
async def correct_manual_event(
    body: CorrectManualEventRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[AccountCommandReceiptResponse]:
    """Append a correction while retaining the original event."""
    try:
        receipt = await asyncio.to_thread(
            handler.correct,
            CorrectManualEventCommand(
                account_id=account_id,
                corrects_event_id=body.corrects_event_id,
                replacement=_event_input(
                    body.replacement, idempotency_key=idempotency_key
                ),
            ),
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=AccountCommandReceiptResponse.model_validate(receipt))


@router.post(
    "/{account_id}/reversals",
    response_model=APIResponse[AccountCommandReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_reverse_account_event",
)
@inject
async def reverse_manual_event(
    body: ReverseManualEventRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[AccountCommandReceiptResponse]:
    """Append a reversal while retaining the referenced event."""
    try:
        receipt = await asyncio.to_thread(
            handler.reverse,
            ReverseManualEventCommand(
                account_id=account_id,
                reverses_event_id=body.reverses_event_id,
                trade_date=body.trade_date.isoformat(),
                settlement_date=body.settlement_date.isoformat(),
                idempotency_key=idempotency_key,
                actor=body.actor,
                note=body.note,
            ),
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=AccountCommandReceiptResponse.model_validate(receipt))


@router.post(
    "/{account_id}/reversals/preview",
    response_model=APIResponse[ReversalPreviewResponse],
    operation_id="portfolio_preview_account_reversal",
)
@inject
async def preview_manual_reversal(
    body: PreviewReversalRequest,
    query: Annotated[AccountLedgerQuery, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[ReversalPreviewResponse]:
    """Dry-run reversing one manual event and show before/after cash & holdings diff."""
    effective_date = clock_daily_end_bound(body.as_of_date, body.phase).isoformat()
    try:
        preview = await asyncio.to_thread(
            query.preview_reversal,
            account_id=account_id,
            reverses_event_id=body.reverses_event_id,
            trade_date=effective_date,
            settlement_date=effective_date,
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    except AppQueryError as exc:
        _raise_query_error(exc)
    return APIResponse(
        data=ReversalPreviewResponse.model_validate(preview),
        read_semantics="pit_asof",
    )


@router.post(
    "/{account_id}/import-csv",
    response_model=APIResponse[CsvImportResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_import_account_csv",
)
@inject
async def import_manual_csv(
    body: ImportManualCsvRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    idempotency_key: OptionalIdempotencyKeyHeader = None,
) -> APIResponse[CsvImportResponse]:
    """Import broker statement CSV/TSV/Tonghuashun rows into MANUAL journal."""
    csv_text, raw_bytes = _decode_statement_payload(
        csv_text=body.csv_text,
        content_base64=body.content_base64,
    )
    try:
        result = await asyncio.to_thread(
            handler.import_csv,
            account_id=account_id,
            csv_text=csv_text,
            actor=body.actor,
            batch_idempotency_key=idempotency_key or body.batch_id,
            parser_format=body.parser_format,
            merge_same_order=body.merge_same_order,
            raw_bytes=raw_bytes,
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=CsvImportResponse.model_validate(result))


@router.post(
    "/{account_id}/statement-imports/preview",
    response_model=APIResponse[StatementImportPreviewResponse],
    operation_id="portfolio_preview_statement_import",
)
@inject
async def preview_manual_statement_import(
    body: PreviewStatementImportRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[StatementImportPreviewResponse]:
    """Dry-run broker statement parsing (Ditto CSV/Tonghuashun), dedup & diff."""
    csv_text, raw_bytes = _decode_statement_payload(
        csv_text=body.csv_text,
        content_base64=body.content_base64,
    )
    raw_content: bytes | str = raw_bytes if raw_bytes is not None else csv_text
    try:
        preview = await asyncio.to_thread(
            handler.preview_statement_import,
            account_id=account_id,
            raw_content=raw_content,
            actor=body.actor,
            batch_idempotency_key=body.batch_id,
            parser_format=body.parser_format,
            merge_same_order=body.merge_same_order,
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=StatementImportPreviewResponse.model_validate(preview))


@router.post(
    "/{account_id}/snapshot-reconciliations",
    response_model=APIResponse[AccountSnapshotReconciliationResponse],
    operation_id="portfolio_reconcile_account_snapshot",
)
@inject
async def reconcile_account_snapshot_route(
    body: ReconcileAccountSnapshotRequest,
    handler: Annotated[ManualAccountCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[AccountSnapshotReconciliationResponse]:
    """Diff broker holdings & cash snapshot vs Ditto ledger and propose drafts."""
    positions = tuple(
        BrokerPositionSnapshotInput(
            symbol_or_id=item.ticker,
            quantity=item.quantity,
            avg_cost=item.avg_cost,
            name=item.name,
        )
        for item in body.broker_positions
    )
    effective_as_of = clock_daily_end_bound(body.as_of_date, body.phase).isoformat()
    try:
        result = await asyncio.to_thread(
            handler.reconcile_snapshot,
            account_id=account_id,
            as_of=effective_as_of,
            broker_cash=body.broker_cash,
            broker_positions=positions,
            snapshot_text=body.snapshot_text,
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(
        data=AccountSnapshotReconciliationResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.post(
    "/{account_id}/attachments",
    response_model=APIResponse[ManualAttachmentResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_upload_account_attachment",
)
@inject
async def upload_manual_attachment(
    body: UploadManualAttachmentRequest,
    handler: Annotated[ManualAttachmentCommandHandler, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[ManualAttachmentResponse]:
    """Store one safe local lightweight snapshot/note under <state_root>/attachments."""
    try:
        receipt = await asyncio.to_thread(
            handler.upload,
            UploadManualAttachmentCommand(
                account_id=account_id,
                filename=body.filename,
                content_base64=body.content_base64,
                existing_refs=body.existing_refs,
            ),
        )
    except AppCommandError as exc:
        _raise_command_error(exc)
    return APIResponse(data=ManualAttachmentResponse.model_validate(receipt))


@router.get(
    "/{account_id}/ledger",
    response_model=APIResponse[AccountLedgerResponse],
    operation_id="portfolio_get_account_ledger",
)
@inject
async def get_manual_account_ledger(
    query: Annotated[AccountLedgerQuery, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    as_of_date: Annotated[date, Query()],
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
    recorded_through: Annotated[datetime | None, Query()] = None,
    consolidated_manual: Annotated[bool, Query()] = False,
) -> APIResponse[AccountLedgerResponse]:
    """Rebuild one MANUAL account view (or virtual ALL_MANUAL aggregate)."""
    effective_as_of = clock_daily_end_bound(as_of_date, phase).isoformat()
    target_account_id = "ALL_MANUAL" if consolidated_manual else account_id
    try:
        result = await asyncio.to_thread(
            query.get_manual,
            account_id=target_account_id,
            as_of=effective_as_of,
            recorded_through=recorded_through,
        )
    except AppQueryError as exc:
        _raise_query_error(exc)
    return APIResponse(
        data=AccountLedgerResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.get(
    "/{account_id}/history",
    response_model=APIResponse[ManualHistoryResponse],
    operation_id="portfolio_get_account_history",
)
@inject
async def get_manual_account_history(
    params: Annotated[ManualHistoryQueryParams, Query()],
    query: Annotated[GetManualHistoryQuery, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    consolidated_manual: Annotated[bool, Query()] = False,
) -> APIResponse[ManualHistoryResponse]:
    """Replay one ledger revision (or ALL_MANUAL aggregate) into a return series."""
    target_account_id = "ALL_MANUAL" if consolidated_manual else account_id
    cutoff = clock_to_shanghai_cutoff(
        params.as_of_date or params.end_date, params.phase
    )
    try:
        result = await asyncio.to_thread(
            query.history,
            AccountHistoryRequest(
                account_id=target_account_id,
                start_date=params.start_date.isoformat(),
                end_date=params.end_date.isoformat(),
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
                data_version_ids=tuple(params.data_version_ids),
                ledger_event_count=params.ledger_event_count,
                ledger_hash=params.ledger_hash,
            ),
        )
    except (AppQueryError, ValueError) as exc:
        raise UnprocessableEntityError(
            str(exc),
            error_code=str(exc.details.get("code", "MANUAL_HISTORY_INVALID"))
            if isinstance(exc, AppQueryError)
            else "MANUAL_HISTORY_INVALID",
        ) from exc
    return APIResponse(
        data=ManualHistoryResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.get(
    "/{account_id}/performance-summary",
    response_model=APIResponse[AccountPerformanceSummaryResponse],
    operation_id="portfolio_get_account_performance_summary",
)
@inject
async def get_account_performance_summary(
    query: Annotated[AccountTrustQueryService, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    end_date: Annotated[date, Query()],
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
    start_date: Annotated[date | None, Query()] = None,
) -> APIResponse[AccountPerformanceSummaryResponse]:
    """Return TWR, MWR/XIRR (0..1), and 7-term Decimal equity conservation."""
    effective_end = clock_daily_end_bound(end_date, phase)
    try:
        summary = await asyncio.to_thread(
            query.get_performance_summary,
            account_id=account_id,
            start_date=start_date,
            end_date=effective_end,
        )
    except AppNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except AppQueryError as exc:
        _raise_query_error(exc)
    return APIResponse(
        data=AccountPerformanceSummaryResponse.model_validate(summary),
        read_semantics="pit_asof",
    )


@router.get(
    "/{account_id}/pending-corporate-actions",
    response_model=APIResponse[PendingCorporateActionListResponse],
    operation_id="portfolio_list_pending_corporate_actions",
)
@inject
async def list_pending_corporate_actions(
    query: Annotated[AccountTrustQueryService, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
    as_of_date: Annotated[date, Query()],
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
) -> APIResponse[PendingCorporateActionListResponse]:
    """List unbooked Manual ex-date dividends/splits and sell-date FIFO dividend tax."""
    effective_as_of = clock_daily_end_bound(as_of_date, phase)
    try:
        items = await asyncio.to_thread(
            query.list_pending_corporate_actions,
            account_id=account_id,
            as_of_date=effective_as_of,
        )
    except AppNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except AppQueryError as exc:
        _raise_query_error(exc)
    return APIResponse(
        data=PendingCorporateActionListResponse(
            as_of_date=effective_as_of,
            items=tuple(
                PendingCorporateActionResponse.model_validate(item) for item in items
            ),
        ),
        read_semantics="pit_asof",
    )
