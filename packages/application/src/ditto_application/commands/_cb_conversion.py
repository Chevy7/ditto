"""Convertible-bond-to-stock paired TRANSFER_OUT / TRANSFER_IN cost carryover."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha256

from ditto_execution.statements import CB_CONVERSION_TAG, ParsedStatementItem
from ditto_kernel.reference import CBProfileRow
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import resolve_effective_events
from ditto_portfolio.accounting.lots import (
    CbConversionTransferRequest,
    LotLedgerEventInput,
    PositionLot,
    apply_ledger_event_to_lots,
    transfer_cb_lots_to_stock,
)

__all__ = [
    "resolve_cb_conversion_items",
]

_ZERO = Decimal("0")
_MONEY_Q = Decimal("0.01")
_PRICE_Q = Decimal("0.0001")
_INFLOW_TYPES = frozenset(
    {
        AccountEventType.BUY,
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
        AccountEventType.SPLIT,
        AccountEventType.MERGE,
    }
)


def _q_money(v: Decimal) -> Decimal:
    return v.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)


def _q_price(v: Decimal) -> Decimal:
    return v.quantize(_PRICE_Q, rounding=ROUND_HALF_UP)


def _is_cb_conv_item(item: ParsedStatementItem) -> bool:
    return CB_CONVERSION_TAG in item.event.tags and item.event.event_type in {
        AccountEventType.TRANSFER_OUT,
        AccountEventType.TRANSFER_IN,
    }


def _apply_committed_event(
    lots: tuple[PositionLot, ...],
    ev: AccountEvent,
) -> tuple[PositionLot, ...]:
    etype = ev.replacement_event_type or ev.event_type
    return apply_ledger_event_to_lots(
        lots,
        LotLedgerEventInput(
            event_id=ev.event_id,
            event_type=etype.value,
            instrument_id=ev.instrument_id,
            ticker=ev.ts_code or str(ev.instrument_id or ""),
            trade_date=date.fromisoformat(ev.trade_date),
            quantity=ev.quantity,
            gross_amount=ev.gross_amount,
            fees=ev.fees,
            tax=ev.tax,
        ),
    )


def _apply_batch_regular_item(
    lots: tuple[PositionLot, ...],
    item: ParsedStatementItem,
) -> tuple[PositionLot, ...]:
    ev = item.event
    return apply_ledger_event_to_lots(
        lots,
        LotLedgerEventInput(
            event_id=f"batch:{ev.idempotency_key}",
            event_type=ev.event_type.value,
            instrument_id=ev.instrument_id,
            ticker=item.raw_symbol or str(ev.instrument_id or ""),
            trade_date=date.fromisoformat(ev.trade_date),
            quantity=ev.quantity,
            gross_amount=ev.gross_amount,
            fees=ev.fees,
            tax=ev.tax,
        ),
    )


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


@dataclass(slots=True)
class _CbPairContext:
    account_id: str
    resolved: list[ParsedStatementItem]
    lots: tuple[PositionLot, ...]
    cb_profile_lookup: Callable[[int], CBProfileRow | None] | None
    errors: list[tuple[int, str]]


@dataclass(frozen=True, slots=True)
class _MatchedCbPair:
    out_idx: int
    in_idx: int
    cb_iid: int
    stock_iid: int
    pair_ord: int
    sort_time: str
    row_order: int


def _item_order_key(item: ParsedStatementItem) -> tuple[str, int]:
    return (item.event.executed_at or "", item.row_numbers[0])


def _index_transfer_in_by_stock(
    ctx: _CbPairContext,
    in_indices: Sequence[int],
) -> dict[int, deque[int]]:
    in_by_stock: dict[int, deque[int]] = defaultdict(deque)
    ordered = sorted(in_indices, key=lambda idx: _item_order_key(ctx.resolved[idx]))
    for i in ordered:
        stock_iid = ctx.resolved[i].event.instrument_id
        if stock_iid is None:
            ctx.errors.append(
                (
                    ctx.resolved[i].row_numbers[0],
                    "可转债转股双腿必须解析有效转债与正股 instrument_id",
                )
            )
            continue
        in_by_stock[stock_iid].append(i)
    return in_by_stock


def _match_same_day_cb_pairs(
    ctx: _CbPairContext,
    *,
    trade_date: str,
    out_indices: Sequence[int],
    in_indices: Sequence[int],
) -> list[_MatchedCbPair]:
    """Match CB TRANSFER_OUT to TRANSFER_IN legs by underlying_instrument_id."""
    if ctx.cb_profile_lookup is None:
        first_idx = out_indices[0] if out_indices else in_indices[0]
        ctx.errors.append(
            (
                ctx.resolved[first_idx].row_numbers[0],
                "可转债转股校验失败: 未配置 reference.cb_profile 档案查询器",
            )
        )
        return []

    sorted_out = sorted(out_indices, key=lambda i: _item_order_key(ctx.resolved[i]))
    in_by_stock = _index_transfer_in_by_stock(ctx, in_indices)
    matched: list[_MatchedCbPair] = []

    for out_i in sorted_out:
        out_item = ctx.resolved[out_i]
        cb_iid = out_item.event.instrument_id
        if cb_iid is None:
            ctx.errors.append(
                (
                    out_item.row_numbers[0],
                    "可转债转股双腿必须解析有效转债与正股 instrument_id",
                )
            )
            continue
        profile = ctx.cb_profile_lookup(cb_iid)
        if profile is None:
            ctx.errors.append(
                (
                    out_item.row_numbers[0],
                    f"可转债转股校验失败: cb_profile 缺少转债 {cb_iid} 档案",
                )
            )
            continue
        expected_stock = profile.underlying_instrument_id
        stock_queue = in_by_stock.get(expected_stock)
        if not stock_queue:
            ctx.errors.append(
                (
                    out_item.row_numbers[0],
                    f"可转债转股校验失败: {trade_date} 转债 {cb_iid} "
                    f"缺少对应正股 {expected_stock} 的转入腿",
                )
            )
            continue
        in_i = stock_queue.popleft()
        in_item = ctx.resolved[in_i]
        matched.append(
            _MatchedCbPair(
                out_idx=out_i,
                in_idx=in_i,
                cb_iid=cb_iid,
                stock_iid=expected_stock,
                pair_ord=len(matched),
                sort_time=out_item.event.executed_at or in_item.event.executed_at or "",
                row_order=min(out_item.row_numbers[0], in_item.row_numbers[0]),
            )
        )

    for leftover in (i for q in in_by_stock.values() for i in q):
        ctx.errors.append(
            (
                ctx.resolved[leftover].row_numbers[0],
                f"可转债转股校验失败: {trade_date} 正股转入腿缺少匹配的转债转出腿",
            )
        )
    return matched


def _enrich_matched_pair(
    ctx: _CbPairContext,
    *,
    trade_date: str,
    pair: _MatchedCbPair,
) -> None:
    td = date.fromisoformat(trade_date)
    out_item = ctx.resolved[pair.out_idx]
    in_item = ctx.resolved[pair.in_idx]
    pair_id = sha256(
        f"{ctx.account_id}|{trade_date}|{pair.cb_iid}|{pair.stock_iid}|"
        f"{out_item.event.quantity.normalize()}|"
        f"{in_item.event.quantity.normalize()}|{pair.pair_ord}".encode()
    ).hexdigest()[:16]
    try:
        xfer = transfer_cb_lots_to_stock(
            ctx.lots,
            CbConversionTransferRequest(
                cb_instrument_id=pair.cb_iid,
                convert_cb_shares=out_item.event.quantity,
                stock_instrument_id=pair.stock_iid,
                stock_ticker=in_item.raw_symbol or str(pair.stock_iid),
                converted_stock_shares=in_item.event.quantity,
                trade_date=td,
                transfer_pair_id=pair_id,
            ),
        )
    except ValueError as exc:
        ctx.errors.append((out_item.row_numbers[0], f"可转债转股批次结转失败: {exc}"))
        return
    ctx.lots = xfer.updated_lots
    cost = _q_money(xfer.transferred_cost_cny)
    if cost <= _ZERO:
        ctx.errors.append((out_item.row_numbers[0], "可转债转股批次账面成本必须为正数"))
        return
    pair_tag = f"transfer_pair:{pair_id}"
    out_price = _q_price(cost / out_item.event.quantity)
    in_price = _q_price(cost / in_item.event.quantity)
    ctx.resolved[pair.out_idx] = replace(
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
    ctx.resolved[pair.in_idx] = replace(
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


def _process_same_day_chronologically(
    ctx: _CbPairContext,
    *,
    trade_date: str,
    committed_same_day: Sequence[AccountEvent],
    new_regular_indices: Sequence[int],
    matched_pairs: Sequence[_MatchedCbPair],
) -> None:
    """Replay same-day committed events, regular items & CB pairs chronologically."""
    actions: list[tuple[tuple[str, int, int, int], str, object]] = []
    has_any_timestamp = (
        any(ev.executed_at for ev in committed_same_day)
        or any(ctx.resolved[i].event.executed_at for i in new_regular_indices)
        or any(p.sort_time for p in matched_pairs)
    )

    def _key(
        executed_at: str | None,
        *,
        is_inflow: bool,
        source_rank: int,
        order_idx: int,
    ) -> tuple[str, int, int, int]:
        flow_rank = 0 if is_inflow else 1
        if has_any_timestamp and executed_at:
            return (executed_at, flow_rank, source_rank, order_idx)
        return ("" if is_inflow else "~", flow_rank, source_rank, order_idx)

    for seq_idx, ev in enumerate(committed_same_day):
        etype = ev.replacement_event_type or ev.event_type
        actions.append(
            (
                _key(
                    ev.executed_at,
                    is_inflow=etype in _INFLOW_TYPES,
                    source_rank=0,
                    order_idx=seq_idx,
                ),
                "committed",
                ev,
            )
        )
    for pos in new_regular_indices:
        item = ctx.resolved[pos]
        actions.append(
            (
                _key(
                    item.event.executed_at,
                    is_inflow=item.event.event_type in _INFLOW_TYPES,
                    source_rank=1,
                    order_idx=item.row_numbers[0],
                ),
                "regular",
                item,
            )
        )
    for pair in matched_pairs:
        actions.append(
            (
                _key(
                    pair.sort_time or None,
                    is_inflow=False,
                    source_rank=1,
                    order_idx=pair.row_order,
                ),
                "cb_pair",
                pair,
            )
        )

    actions.sort(key=lambda entry: entry[0])
    for _sort_key, kind, payload in actions:
        if kind == "committed" and isinstance(payload, AccountEvent):
            ctx.lots = _apply_committed_event(ctx.lots, payload)
        elif kind == "regular" and isinstance(payload, ParsedStatementItem):
            ctx.lots = _apply_batch_regular_item(ctx.lots, payload)
        elif kind == "cb_pair" and isinstance(payload, _MatchedCbPair):
            _enrich_matched_pair(ctx, trade_date=trade_date, pair=payload)


def _partition_date_batch_items(
    ctx: _CbPairContext,
    *,
    positions: Sequence[int],
    journal: AccountEventJournalPort,
) -> tuple[list[int], list[int], list[int]]:
    out_new: list[int] = []
    in_new: list[int] = []
    regular_new: list[int] = []
    for pos in positions:
        item = ctx.resolved[pos]
        existing = journal.find_by_idempotency_key(
            ctx.account_id, item.event.idempotency_key
        )
        if _is_cb_conv_item(item):
            if existing is not None:
                ctx.resolved[pos] = _align_existing_leg(item, existing)
            elif item.event.event_type is AccountEventType.TRANSFER_OUT:
                out_new.append(pos)
            else:
                in_new.append(pos)
        elif existing is None:
            regular_new.append(pos)
    return out_new, in_new, regular_new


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

    effective_committed = sorted(
        resolve_effective_events(journal.list_events(account_id)),
        key=lambda ev: (
            ev.trade_date,
            ev.executed_at or "",
            ev.recorded_at,
            ev.event_id,
        ),
    )
    j_cursor = 0
    j_total = len(effective_committed)

    ctx = _CbPairContext(
        account_id=account_id,
        resolved=list(items),
        lots=(),
        cb_profile_lookup=cb_profile_lookup,
        errors=[],
    )

    indices_by_date: dict[str, list[int]] = defaultdict(list)
    for pos, item in enumerate(ctx.resolved):
        indices_by_date[item.event.trade_date].append(pos)

    for cur_date in sorted(indices_by_date):
        while (
            j_cursor < j_total and effective_committed[j_cursor].trade_date < cur_date
        ):
            ctx.lots = _apply_committed_event(ctx.lots, effective_committed[j_cursor])
            j_cursor += 1

        committed_same_day: list[AccountEvent] = []
        while (
            j_cursor < j_total and effective_committed[j_cursor].trade_date == cur_date
        ):
            committed_same_day.append(effective_committed[j_cursor])
            j_cursor += 1

        out_new, in_new, regular_new = _partition_date_batch_items(
            ctx, positions=indices_by_date[cur_date], journal=journal
        )
        matched_pairs = (
            _match_same_day_cb_pairs(
                ctx,
                trade_date=cur_date,
                out_indices=out_new,
                in_indices=in_new,
            )
            if (out_new or in_new)
            else []
        )
        _process_same_day_chronologically(
            ctx,
            trade_date=cur_date,
            committed_same_day=committed_same_day,
            new_regular_indices=regular_new,
            matched_pairs=matched_pairs,
        )

    return tuple(ctx.resolved), ctx.errors
