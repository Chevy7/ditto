"""Formal local PAPER account, session, execution, and recovery routes."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.paper_account import (
    CreatePaperAccountCommand,
    CreatePaperAccountHandler,
)
from ditto_application.commands.paper_session import (
    CreatePaperSessionCommand,
    PaperSessionCommandHandler,
    PausePaperSessionCommand,
    ReconcilePaperSessionCommand,
    StartPaperSessionCommand,
)
from ditto_application.contracts.paper import (
    PaperFillAssumptionInput,
    PaperInstrumentRulesInput,
    PaperMarketSnapshotInput,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppProcessError,
    AppQueryError,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperOrderCommand,
    OperatePaperSession,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.queries.account_catalog import (
    ListPaperAccountsQuery,
    ListPaperSessionsQuery,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.paper_session import GetPaperSessionQuery
from ditto_application.queries.portfolio_history import (
    GetPaperHistoryQuery,
    PaperHistoryRequest,
    PaperHistoryResolveInput,
)
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestionQuery,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Header, Path, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.api.query_clock import (
    clock_daily_end_bound,
    clock_to_close_cutoff,
    clock_to_shanghai_cutoff,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.paper import (
    CreatePaperAccountRequest,
    CreatePaperSessionRequest,
    OperatePaperOrderRequest,
    PaperAccountCatalogResponse,
    PaperAccountLedgerResponse,
    PaperAccountReceiptResponse,
    PaperAutoFollowRequest,
    PaperAutoFollowResponse,
    PaperAutoFollowRunRequest,
    PaperAutoFollowRunResponse,
    PaperExecutionReceiptResponse,
    PaperHistoryQueryParams,
    PaperHistoryResponse,
    PaperReconciliationResponse,
    PaperRecoverResponse,
    PaperSessionCatalogResponse,
    PaperSessionCommandResponse,
    PaperSessionReadResponse,
    PaperSessionResponse,
    PaperSignalSuggestionsResponse,
    PausePaperSessionRequest,
)

router = APIRouter(prefix="/portfolio/paper", tags=["portfolio"])


def _raise_error(exc: Exception) -> Never:
    if isinstance(exc, (AppNotFoundError,)) or (
        isinstance(exc, AppQueryError)
        and exc.details.get("code")
        in {"PAPER_SESSION_NOT_FOUND", "STRATEGY_VERSION_NOT_FOUND"}
    ):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        raise ConflictError(str(exc), error_code="PAPER_CONFLICT") from exc
    code = (
        str(exc.details.get("code") or "PAPER_INPUT_INVALID")
        if isinstance(exc, (AppCommandError, AppProcessError, AppQueryError))
        else "PAPER_INPUT_INVALID"
    )
    raise UnprocessableEntityError(
        str(exc),
        error_code=code,
    ) from exc


@router.post(
    "/accounts",
    response_model=APIResponse[PaperAccountReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_create_paper_account",
)
@inject
async def create_paper_account(
    body: CreatePaperAccountRequest,
    handler: Annotated[CreatePaperAccountHandler, FromComponent()],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ],
) -> APIResponse[PaperAccountReceiptResponse]:
    """Create or replay a PAPER account with immutable opening cash."""
    try:
        receipt = await asyncio.to_thread(
            handler.handle,
            CreatePaperAccountCommand(
                account_id=body.account_id,
                name=body.name,
                opened_at=body.opened_at,
                trade_date=body.trade_date.isoformat(),
                initial_cash=body.initial_cash,
                idempotency_key=idempotency_key,
                currency=body.currency,
            ),
        )
    except (AppCommandError, ValueError) as exc:
        _raise_error(exc)
    return APIResponse(data=PaperAccountReceiptResponse.model_validate(receipt))


@router.get(
    "/accounts/{account_id}/ledger",
    response_model=APIResponse[PaperAccountLedgerResponse],
    operation_id="portfolio_get_paper_account_ledger",
)
@inject
async def get_paper_account_ledger(
    account_id: Annotated[str, Path(min_length=1)],
    as_of_date: Annotated[date, Query()],
    query: Annotated[AccountLedgerQuery, FromComponent()],
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
    recorded_through: Annotated[datetime | None, Query()] = None,
) -> APIResponse[PaperAccountLedgerResponse]:
    """Rebuild one exact PAPER account ledger at the requested date."""
    effective_as_of = clock_daily_end_bound(as_of_date, phase).isoformat()
    try:
        result = await asyncio.to_thread(
            query.get_paper,
            account_id=account_id,
            as_of=effective_as_of,
            recorded_through=recorded_through,
        )
    except AppQueryError as exc:
        _raise_error(exc)
    return APIResponse(
        data=PaperAccountLedgerResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.get(
    "/accounts/{account_id}/history",
    response_model=APIResponse[PaperHistoryResponse],
    operation_id="portfolio_get_paper_account_history",
)
@inject
async def get_paper_account_history(
    params: Annotated[PaperHistoryQueryParams, Query()],
    query: Annotated[GetPaperHistoryQuery, FromComponent()],
    account_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[PaperHistoryResponse]:
    """Replay one session-bound PAPER revision into a return series."""
    cutoff = (
        clock_to_shanghai_cutoff(params.as_of_date or params.end_date, params.phase)
        if params.as_of_date is not None or params.phase == "PRE_OPEN"
        else None
    )
    try:
        if (
            params.session_id is not None
            and cutoff is not None
            and params.data_version_ids is not None
            and params.ledger_event_count is not None
            and params.ledger_hash is not None
        ):
            result = await asyncio.to_thread(
                query.history,
                PaperHistoryRequest(
                    account_id=account_id,
                    session_id=params.session_id,
                    start_date=params.start_date.isoformat(),
                    end_date=params.end_date.isoformat(),
                    knowledge_cutoff=cutoff,
                    publication_cutoff=cutoff,
                    data_version_ids=tuple(params.data_version_ids),
                    ledger_event_count=params.ledger_event_count,
                    ledger_hash=params.ledger_hash,
                ),
            )
        else:
            result = await asyncio.to_thread(
                query.resolve_and_history,
                PaperHistoryResolveInput(
                    account_id=account_id,
                    start_date=params.start_date.isoformat(),
                    end_date=params.end_date.isoformat(),
                    session_id=params.session_id,
                    knowledge_cutoff=cutoff,
                    publication_cutoff=cutoff,
                    data_version_ids=(
                        tuple(params.data_version_ids)
                        if params.data_version_ids is not None
                        else None
                    ),
                    ledger_event_count=params.ledger_event_count,
                    ledger_hash_value=params.ledger_hash,
                ),
            )
    except (AppQueryError, ValueError) as exc:
        if (
            isinstance(exc, AppQueryError)
            and exc.details.get("code") == "PAPER_HISTORY_SESSION_NOT_FOUND"
        ):
            raise NotFoundError(str(exc)) from exc
        raise UnprocessableEntityError(
            str(exc),
            error_code=str(exc.details.get("code", "PAPER_HISTORY_INVALID"))
            if isinstance(exc, AppQueryError)
            else "PAPER_HISTORY_INVALID",
        ) from exc
    return APIResponse(
        data=PaperHistoryResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.get(
    "/accounts",
    response_model=APIResponse[PaperAccountCatalogResponse],
    operation_id="portfolio_list_paper_accounts",
)
@inject
async def list_paper_accounts(
    query: Annotated[ListPaperAccountsQuery, FromComponent()],
) -> APIResponse[PaperAccountCatalogResponse]:
    """List every PAPER account in deterministic id order."""
    accounts = await asyncio.to_thread(query.list)
    return APIResponse(
        data=PaperAccountCatalogResponse.model_validate({"accounts": accounts}),
        read_semantics="latest_available",
    )


@router.get(
    "/accounts/{account_id}/sessions",
    response_model=APIResponse[PaperSessionCatalogResponse],
    operation_id="portfolio_list_paper_account_sessions",
)
@inject
async def list_paper_account_sessions(
    account_id: Annotated[str, Path(min_length=1)],
    query: Annotated[ListPaperSessionsQuery, FromComponent()],
) -> APIResponse[PaperSessionCatalogResponse]:
    """List one account's paper sessions in deterministic trade-date order."""
    sessions = await asyncio.to_thread(query.list, account_id)
    return APIResponse(
        data=PaperSessionCatalogResponse.model_validate({"sessions": sessions}),
        read_semantics="latest_available",
    )


@router.get(
    "/accounts/{account_id}/auto-follow",
    response_model=APIResponse[PaperAutoFollowResponse],
    operation_id="portfolio_get_paper_auto_follow",
)
@inject
async def get_paper_auto_follow(
    account_id: Annotated[str, Path(min_length=1)],
    automation: Annotated[Wave2EodSignalAutomation, FromComponent()],
) -> APIResponse[PaperAutoFollowResponse]:
    """Read mechanical auto-follow configuration for one PAPER account."""
    try:
        binding = await asyncio.to_thread(automation.get_paper_auto_follow, account_id)
    except (AppCommandError, AppConflictError, AppNotFoundError, ValueError) as exc:
        _raise_error(exc)
    if binding is None:
        return APIResponse(
            data=PaperAutoFollowResponse(
                account_id=account_id,
                strategy_id=None,
                strategy_portfolio_id=None,
                auto_follow=False,
                price_mode="next_open",
                slippage_bps=2.0,
                updated_at=None,
            ),
            read_semantics="latest_available",
        )
    portfolio_id = (
        binding.strategy_id.removeprefix("portfolio:")
        if binding.strategy_id.startswith("portfolio:")
        else None
    )
    return APIResponse(
        data=PaperAutoFollowResponse(
            account_id=binding.account_id,
            strategy_id=binding.strategy_id,
            strategy_portfolio_id=portfolio_id,
            auto_follow=binding.auto_follow,
            price_mode=binding.price_mode,
            slippage_bps=binding.slippage_bps,
            updated_at=binding.updated_at,
        ),
        read_semantics="latest_available",
    )


@router.put(
    "/accounts/{account_id}/auto-follow",
    response_model=APIResponse[PaperAutoFollowResponse],
    operation_id="portfolio_configure_paper_auto_follow",
)
@inject
async def configure_paper_auto_follow(
    account_id: Annotated[str, Path(min_length=1)],
    body: PaperAutoFollowRequest,
    automation: Annotated[Wave2EodSignalAutomation, FromComponent()],
) -> APIResponse[PaperAutoFollowResponse]:
    """Bind or toggle mechanical Wave 2 auto-follow for one PAPER account."""
    resolved_strategy_id = (
        f"portfolio:{body.strategy_portfolio_id}"
        if body.strategy_portfolio_id
        else (body.strategy_id or "")
    )
    try:
        binding = await asyncio.to_thread(
            automation.configure_paper_auto_follow,
            account_id=account_id,
            strategy_id=resolved_strategy_id,
            auto_follow=body.auto_follow,
            price_mode=body.price_mode,
            slippage_bps=body.slippage_bps,
        )
    except (AppCommandError, AppConflictError, AppNotFoundError, ValueError) as exc:
        _raise_error(exc)
    portfolio_id = (
        binding.strategy_id.removeprefix("portfolio:")
        if binding.strategy_id.startswith("portfolio:")
        else None
    )
    return APIResponse(
        data=PaperAutoFollowResponse(
            account_id=binding.account_id,
            strategy_id=binding.strategy_id,
            strategy_portfolio_id=portfolio_id,
            auto_follow=binding.auto_follow,
            price_mode=binding.price_mode,
            slippage_bps=binding.slippage_bps,
            updated_at=binding.updated_at,
        )
    )


@router.post(
    "/accounts/{account_id}/auto-follow/run",
    response_model=APIResponse[PaperAutoFollowRunResponse],
    operation_id="portfolio_run_paper_auto_follow",
)
@inject
async def run_paper_auto_follow(
    account_id: Annotated[str, Path(min_length=1)],
    body: PaperAutoFollowRunRequest,
    automation: Annotated[Wave2EodSignalAutomation, FromComponent()],
) -> APIResponse[PaperAutoFollowRunResponse]:
    """Deterministically execute due target signals for one auto-follow account."""
    try:
        receipt = await asyncio.to_thread(
            automation.run_paper_auto_follow,
            account_id=account_id,
            trade_date=body.trade_date,
        )
    except (
        AppCommandError,
        AppConflictError,
        AppNotFoundError,
        AppProcessError,
        ValueError,
    ) as exc:
        _raise_error(exc)
    return APIResponse(data=PaperAutoFollowRunResponse.model_validate(receipt))


@router.post(
    "/sessions",
    response_model=APIResponse[PaperSessionCommandResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_create_paper_session",
)
@inject
async def create_paper_session(
    body: CreatePaperSessionRequest,
    handler: Annotated[PaperSessionCommandHandler, FromComponent()],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ] = None,
) -> APIResponse[PaperSessionCommandResponse]:
    """Create and optionally start one formal paper session."""
    try:
        trade_date_s = body.trade_date.isoformat()
        if (
            body.session_id is None
            or body.strategy_id is None
            or idempotency_key is None
        ):
            session_id, strategy_id, resolved_key = await asyncio.to_thread(
                handler.resolve_session_defaults,
                account_id=body.account_id,
                trade_date=trade_date_s,
                session_id=body.session_id,
                strategy_id=body.strategy_id,
                idempotency_key=idempotency_key,
            )
        else:
            session_id = body.session_id
            strategy_id = body.strategy_id
            resolved_key = idempotency_key
        receipt = await asyncio.to_thread(
            handler.create,
            CreatePaperSessionCommand(
                session_id=session_id,
                account_id=body.account_id,
                strategy_id=strategy_id,
                trade_date=trade_date_s,
                idempotency_key=resolved_key,
            ),
        )
        if body.start_immediately:
            receipt = await asyncio.to_thread(
                handler.start,
                StartPaperSessionCommand(
                    session_id=session_id,
                    idempotency_key=f"{resolved_key}:start",
                ),
            )
    except (AppCommandError, ValueError) as exc:
        _raise_error(exc)
    return APIResponse(data=PaperSessionCommandResponse.model_validate(receipt))


@router.get(
    "/sessions/{session_id}",
    response_model=APIResponse[PaperSessionReadResponse],
    operation_id="portfolio_get_paper_session",
)
@inject
async def get_paper_session(
    session_id: Annotated[str, Path(min_length=1)],
    query: Annotated[GetPaperSessionQuery, FromComponent()],
) -> APIResponse[PaperSessionReadResponse]:
    """Read exact session, execution, fill, lineage, and EOD evidence."""
    try:
        result = await asyncio.to_thread(query.get, session_id)
    except AppQueryError as exc:
        _raise_error(exc)
    executions = tuple(
        PaperExecutionReceiptResponse.from_info(status="replayed", info=execution)
        for execution in result.executions
    )
    return APIResponse(
        read_semantics="latest_available",
        data=PaperSessionReadResponse(
            session=PaperSessionResponse.model_validate(result.session),
            executions=executions,
            latest_reconciliation=(
                PaperReconciliationResponse.model_validate(result.latest_reconciliation)
                if result.latest_reconciliation is not None
                else None
            ),
        ),
    )


@router.get(
    "/sessions/{session_id}/signal-suggestions",
    response_model=APIResponse[PaperSignalSuggestionsResponse],
    operation_id="portfolio_get_paper_session_signal_suggestions",
)
@inject
async def get_paper_session_signal_suggestions(
    session_id: Annotated[str, Path(min_length=1)],
    signal_date: Annotated[date, Query(description="回放信号的信号日")],
    query: Annotated[StrategySignalSuggestionQuery, FromComponent()],
) -> APIResponse[PaperSignalSuggestionsResponse]:
    """Replay one bound strategy version's signals as advisory suggestions."""
    try:
        result = await asyncio.to_thread(
            query.for_session,
            session_id=session_id,
            signal_date=signal_date.isoformat(),
        )
    except (AppQueryError, AppConflictError) as exc:
        _raise_error(exc)
    return APIResponse(
        data=PaperSignalSuggestionsResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.post(
    "/sessions/{session_id}/orders",
    response_model=APIResponse[PaperExecutionReceiptResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_operate_paper_order",
)
@inject
async def operate_paper_order(
    body: OperatePaperOrderRequest,
    process: Annotated[OperatePaperSession, FromComponent()],
    session_id: Annotated[str, Path(min_length=1)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ],
) -> APIResponse[PaperExecutionReceiptResponse]:
    """Execute or replay one complete deterministic paper-order input."""
    try:
        command = _operate_command(session_id, body, idempotency_key=idempotency_key)
        receipt = await asyncio.to_thread(process.execute, command)
    except (AppCommandError, AppProcessError, ValueError) as exc:
        _raise_error(exc)
    return APIResponse(
        data=PaperExecutionReceiptResponse.from_info(
            status="replayed" if receipt.status == "replayed" else "created",
            info=receipt.execution,
        )
    )


@router.post(
    "/sessions/{session_id}/pause",
    response_model=APIResponse[PaperSessionCommandResponse],
    operation_id="portfolio_pause_paper_session",
)
@inject
async def pause_paper_session(
    body: PausePaperSessionRequest,
    handler: Annotated[PaperSessionCommandHandler, FromComponent()],
    session_id: Annotated[str, Path(min_length=1)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ],
) -> APIResponse[PaperSessionCommandResponse]:
    """Pause or replay one formal paper session transition."""
    try:
        receipt = await asyncio.to_thread(
            handler.pause,
            PausePaperSessionCommand(
                session_id=session_id,
                idempotency_key=idempotency_key,
                reason=body.reason,
            ),
        )
    except AppCommandError as exc:
        _raise_error(exc)
    return APIResponse(data=PaperSessionCommandResponse.model_validate(receipt))


@router.post(
    "/sessions/{session_id}/reconcile",
    response_model=APIResponse[PaperReconciliationResponse],
    operation_id="portfolio_reconcile_paper_session",
)
@inject
async def reconcile_paper_session(
    handler: Annotated[PaperSessionCommandHandler, FromComponent()],
    session_id: Annotated[str, Path(min_length=1)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ],
) -> APIResponse[PaperReconciliationResponse]:
    """Create or replay a fill-to-ledger EOD checksum."""
    try:
        receipt = await asyncio.to_thread(
            handler.reconcile,
            ReconcilePaperSessionCommand(
                session_id=session_id,
                idempotency_key=idempotency_key,
            ),
        )
    except AppCommandError as exc:
        _raise_error(exc)
    return APIResponse(data=PaperReconciliationResponse.model_validate(receipt))


@router.post(
    "/sessions/{session_id}/recover",
    response_model=APIResponse[PaperRecoverResponse],
    operation_id="portfolio_recover_paper_session",
)
@inject
async def recover_paper_session(
    process: Annotated[OperatePaperSession, FromComponent()],
    session_id: Annotated[str, Path(min_length=1)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ],
) -> APIResponse[PaperRecoverResponse]:
    """Repair ledger markers after an interrupted paper operation."""
    try:
        recovered = await asyncio.to_thread(process.recover, session_id)
    except (AppCommandError, AppProcessError) as exc:
        _raise_error(exc)
    return APIResponse(
        data=PaperRecoverResponse(
            idempotency_key=idempotency_key,
            recovered_execution_count=len(recovered),
        )
    )


def _operate_command(
    session_id: str,
    body: OperatePaperOrderRequest,
    *,
    idempotency_key: str,
) -> OperatePaperOrderCommand:
    return OperatePaperOrderCommand(
        session_id=session_id,
        idempotency_key=idempotency_key,
        order_id=body.order_id,
        instrument_id=body.instrument_id,
        side=body.side,
        order_type=body.order_type,
        quantity=body.quantity,
        price=body.price,
        trade_date=body.trade_date.isoformat(),
        decision_at=body.decision_at,
        execution_at=body.execution_at,
        settlement_date=body.settlement_date.isoformat(),
        market=PaperMarketSnapshotInput(
            dataset_id=body.market.dataset_id,
            source=body.market.source,
            source_snapshot_id=body.market.source_snapshot_id,
            observed_at=body.market.observed_at,
            publication_cutoff=clock_to_close_cutoff(
                body.market.as_of_date, body.market.phase
            ),
            open=body.market.open,
            high=body.market.high,
            low=body.market.low,
            close=body.market.close,
            prev_close=body.market.prev_close,
            volume=body.market.volume,
            amount=body.market.amount,
            is_suspended=body.market.is_suspended,
            limit_up=body.market.limit_up,
            limit_down=body.market.limit_down,
            avg_volume_20d=body.market.avg_volume_20d,
            vwap=body.market.vwap,
        ),
        rules=PaperInstrumentRulesInput(
            asset_class=body.rules.asset_class,
            exchange=body.rules.exchange,
            currency=body.rules.currency,
            tick_size=body.rules.tick_size,
            lot_size=body.rules.lot_size,
            multiplier=body.rules.multiplier,
            board_segment=body.rules.board_segment,
            lifecycle_state=body.rules.lifecycle_state,
            settlement_cycle=body.rules.settlement_cycle,
            price_limit_pct=body.rules.price_limit_rate,
            order_types_supported=tuple(body.rules.order_types_supported),
            max_limit_order_quantity=body.rules.max_limit_order_quantity,
            max_market_order_quantity=body.rules.max_market_order_quantity,
            min_order_quantity=body.rules.min_order_quantity,
            commission_rate=body.rules.commission_rate,
            min_commission=body.rules.min_commission,
            stamp_duty_rate=body.rules.stamp_duty_rate,
            transfer_fee_rate=body.rules.transfer_fee_rate,
        ),
        assumption=PaperFillAssumptionInput(
            assumption_id=body.assumption.assumption_id,
            version=body.assumption.version,
            reference_price_field=body.assumption.reference_price_field,
            slippage_bps=body.assumption.slippage_bps,
        ),
    )
