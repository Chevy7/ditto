"""Convertible-bond-to-stock paired TRANSFER_OUT / TRANSFER_IN cost carryover."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha256

from ditto_execution.statements import ParsedStatementItem
from ditto_kernel.reference import CBProfileRow
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import resolve_effective_events
from ditto_portfolio.accounting.lots import (
    CbConversionTransferRequest,
    PositionLot,
    add_position_lot,
    consume_lots_fifo,
    transfer_cb_lots_to_stock,
)

__all__ = [
    "CB_CONVERSION_TAG",
    "resolve_cb_conversion_items",
]

CB_CONVERSION_TAG = "可转债转股"
_ZERO = Decimal("0")
_MONEY_Q = Decimal("0.01")
_PRICE_Q = Decimal("0.0001")


def _q_money(v: Decimal) -> Decimal:
    return v.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)


def _q_price(v: Decimal) -> Decimal:
    return v.quantize(_PRICE_Q, rounding=ROUND_HALF_UP)


def _lots_from_effective_events(
    events: Sequence[AccountEvent],
) -> tuple[PositionLot, ...]:
    """Reconstruct FIFO PositionLots from prior effective journal events."""
    lots: tuple[PositionLot, ...] = ()
    for ev in resolve_effective_events(events):
        etype = ev.replacement_event_type or ev.event_type
        iid = ev.instrument_id
        if iid is None:
            continue
        td = date.fromisoformat(ev.trade_date)
        ticker = ev.ts_code or str(iid)
        if etype in {
            AccountEventType.BUY,
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
        }:
            cost = (
                ev.gross_amount + ev.fees + ev.tax
                if etype is AccountEventType.BUY
                else ev.gross_amount
            )
            lots = add_position_lot(
                lots,
                PositionLot(
                    lot_id=ev.event_id,
                    instrument_id=iid,
                    ticker=ticker,
                    acquired_date=td,
                    shares=ev.quantity,
                    total_cost_cny=max(_ZERO, cost),
                ),
            )
        elif etype in {AccountEventType.SELL, AccountEventType.TRANSFER_OUT}:
            try:
                lots = consume_lots_fifo(
                    lots,
                    instrument_id=iid,
                    shares_to_consume=ev.quantity,
                ).remaining_lots
            except ValueError:
                pass
    return lots


def _is_cb_conv_item(item: ParsedStatementItem) -> bool:
    return CB_CONVERSION_TAG in item.event.tags and item.event.event_type in {
        AccountEventType.TRANSFER_OUT,
        AccountEventType.TRANSFER_IN,
    }


def _apply_regular_item_to_lots(
    lots: tuple[PositionLot, ...],
    item: ParsedStatementItem,
) -> tuple[PositionLot, ...]:
    ev = item.event
    iid = ev.instrument_id
    if iid is None or ev.quantity <= _ZERO:
        return lots
    td = date.fromisoformat(ev.trade_date)
    if ev.event_type in {
        AccountEventType.BUY,
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
    }:
        cost = (
            ev.gross_amount + ev.fees + ev.tax
            if ev.event_type is AccountEventType.BUY
            else ev.gross_amount
        )
        return add_position_lot(
            lots,
            PositionLot(
                lot_id=f"batch:{ev.idempotency_key}",
                instrument_id=iid,
                ticker=item.raw_symbol or str(iid),
                acquired_date=td,
                shares=ev.quantity,
                total_cost_cny=max(_ZERO, cost),
            ),
        )
    if ev.event_type in {AccountEventType.SELL, AccountEventType.TRANSFER_OUT}:
        try:
            return consume_lots_fifo(
                lots,
                instrument_id=iid,
                shares_to_consume=ev.quantity,
            ).remaining_lots
        except ValueError:
            return lots
    return lots


def _align_existing_leg(
    item: ParsedStatementItem,
    existing: AccountEvent,
) -> ParsedStatementItem:
    """Preserve already-committed CB transfer cost/tags for clean idempotent skip."""
    return replace(
        item,
        event=replace(
            item.event,
            price=existing.price,
            gross_amount=existing.gross_amount,
            net_cash=existing.net_cash,
            external_reference=existing.external_reference,
            tags=existing.tags,
        ),
    )


def _validate_cb_underlying(
    *,
    cb_iid: int,
    stock_iid: int,
    cb_profile_lookup: Callable[[int], CBProfileRow | None] | None,
) -> str | None:
    if cb_profile_lookup is None:
        return None
    profile = cb_profile_lookup(cb_iid)
    if profile is None:
        return f"可转债转股校验失败: reference.cb_profile 缺少转债 {cb_iid} 的合约档案"
    if profile.underlying_instrument_id != stock_iid:
        return (
            f"可转债转股校验失败: 转债 {cb_iid} 对应正股应为 "
            f"{profile.underlying_instrument_id}, 实际转入 {stock_iid}"
        )
    return None


@dataclass(slots=True)
class _CbPairContext:
    account_id: str
    resolved: list[ParsedStatementItem]
    lots: tuple[PositionLot, ...]
    cb_profile_lookup: Callable[[int], CBProfileRow | None] | None
    errors: list[tuple[int, str]]


def _pair_and_enrich_date_legs(
    ctx: _CbPairContext,
    *,
    trade_date: str,
    out_indices: Sequence[int],
    in_indices: Sequence[int],
) -> None:
    if len(out_indices) != len(in_indices):
        first_idx = out_indices[0] if out_indices else in_indices[0]
        row_num = ctx.resolved[first_idx].row_numbers[0]
        ctx.errors.append(
            (
                row_num,
                f"可转债转股 {trade_date} 缺少配对双腿 "
                f"(转出 {len(out_indices)} 笔, 转入 {len(in_indices)} 笔)",
            )
        )
        return

    td = date.fromisoformat(trade_date)
    for pair_ord, (out_i, in_i) in enumerate(zip(out_indices, in_indices, strict=True)):
        out_item = ctx.resolved[out_i]
        in_item = ctx.resolved[in_i]
        cb_iid = out_item.event.instrument_id
        stock_iid = in_item.event.instrument_id
        if cb_iid is None or stock_iid is None:
            ctx.errors.append(
                (
                    out_item.row_numbers[0],
                    "可转债转股双腿必须解析有效转债与正股 instrument_id",
                )
            )
            continue
        err_msg = _validate_cb_underlying(
            cb_iid=cb_iid,
            stock_iid=stock_iid,
            cb_profile_lookup=ctx.cb_profile_lookup,
        )
        if err_msg is not None:
            ctx.errors.append((in_item.row_numbers[0], err_msg))
            continue

        pair_id = sha256(
            f"{ctx.account_id}|{trade_date}|{cb_iid}|{stock_iid}|"
            f"{out_item.event.quantity.normalize()}|"
            f"{in_item.event.quantity.normalize()}|{pair_ord}".encode()
        ).hexdigest()[:16]
        try:
            xfer = transfer_cb_lots_to_stock(
                ctx.lots,
                CbConversionTransferRequest(
                    cb_instrument_id=cb_iid,
                    convert_cb_shares=out_item.event.quantity,
                    stock_instrument_id=stock_iid,
                    stock_ticker=in_item.raw_symbol or str(stock_iid),
                    converted_stock_shares=in_item.event.quantity,
                    trade_date=td,
                    transfer_pair_id=pair_id,
                ),
            )
        except ValueError as exc:
            ctx.errors.append(
                (out_item.row_numbers[0], f"可转债转股批次结转失败: {exc}")
            )
            continue
        ctx.lots = xfer.updated_lots
        cost = _q_money(xfer.transferred_cost_cny)
        if cost <= _ZERO:
            ctx.errors.append(
                (out_item.row_numbers[0], "可转债转股批次账面成本必须为正数")
            )
            continue
        pair_tag = f"transfer_pair:{pair_id}"
        out_price = _q_price(cost / out_item.event.quantity)
        in_price = _q_price(cost / in_item.event.quantity)
        ctx.resolved[out_i] = replace(
            out_item,
            event=replace(
                out_item.event,
                price=out_price,
                gross_amount=cost,
                net_cash=_ZERO,
                external_reference=(
                    out_item.event.external_reference or f"cb_transfer:{pair_id}"
                ),
                tags=(*out_item.event.tags, pair_tag),
            ),
        )
        ctx.resolved[in_i] = replace(
            in_item,
            event=replace(
                in_item.event,
                price=in_price,
                gross_amount=cost,
                net_cash=_ZERO,
                external_reference=(
                    in_item.event.external_reference or f"cb_transfer:{pair_id}"
                ),
                tags=(*in_item.event.tags, pair_tag),
            ),
        )


def resolve_cb_conversion_items(
    *,
    account_id: str,
    items: Sequence[ParsedStatementItem],
    journal: AccountEventJournalPort,
    cb_profile_lookup: Callable[[int], CBProfileRow | None] | None,
) -> tuple[tuple[ParsedStatementItem, ...], list[tuple[int, str]]]:
    """
    Validate & enrich CB conversion TRANSFER_OUT/TRANSFER_IN legs with PositionLot cost.

    Already-imported conversion legs (matching existing ``idempotency_key`` in the
    journal) are aligned with the committed event so overlapping re-imports skip
    100% idempotently without double-consuming depleted CB lots.
    """
    if not any(_is_cb_conv_item(it) for it in items):
        return tuple(items), []

    ctx = _CbPairContext(
        account_id=account_id,
        resolved=list(items),
        lots=_lots_from_effective_events(journal.list_events(account_id)),
        cb_profile_lookup=cb_profile_lookup,
        errors=[],
    )

    idx = 0
    total = len(ctx.resolved)
    while idx < total:
        cur_date = ctx.resolved[idx].event.trade_date
        end = idx
        while end < total and ctx.resolved[end].event.trade_date == cur_date:
            end += 1

        out_new: list[int] = []
        in_new: list[int] = []
        for pos in range(idx, end):
            item = ctx.resolved[pos]
            existing = journal.find_by_idempotency_key(
                account_id, item.event.idempotency_key
            )
            if _is_cb_conv_item(item):
                if existing is not None:
                    ctx.resolved[pos] = _align_existing_leg(item, existing)
                elif item.event.event_type is AccountEventType.TRANSFER_OUT:
                    out_new.append(pos)
                else:
                    in_new.append(pos)
            elif existing is None:
                ctx.lots = _apply_regular_item_to_lots(ctx.lots, item)

        if out_new or in_new:
            _pair_and_enrich_date_legs(
                ctx,
                trade_date=cur_date,
                out_indices=out_new,
                in_indices=in_new,
            )
        idx = end

    return tuple(ctx.resolved), ctx.errors
