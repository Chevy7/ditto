"""Broker holdings & cash snapshot reconciliation against Ditto's ledger."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from typing import Final, Literal

from ditto_execution.statements import (
    StatementParseValidationError,
    SymbolResolver,
    decode_statement_bytes,
)
from ditto_portfolio.account_projection import (
    PortfolioPositionSnapshot,
    PortfolioSnapshot,
)

from ditto_application.exceptions import AppCommandError

__all__ = [
    "AccountSnapshotReconciliationResult",
    "BrokerPositionSnapshotInput",
    "InstrumentLabelLookup",
    "MarketPriceLookup",
    "PositionReconciliationDiff",
    "ReconciliationAdjustmentDraft",
    "ReconciliationLookups",
    "parse_broker_snapshot_text",
    "reconcile_account_snapshot",
]

type InstrumentLabelLookup = Callable[[int], tuple[str, str] | None]
type MarketPriceLookup = Callable[[int, date], Decimal | None]


@dataclass(frozen=True, slots=True)
class ReconciliationLookups:
    """Optional resolver & price callbacks for broker snapshot reconciliation."""

    symbol_resolver: SymbolResolver | None = None
    label_lookup: InstrumentLabelLookup | None = None
    market_price_lookup: MarketPriceLookup | None = None


type PositionDiffStatus = Literal[
    "matched",
    "qty_mismatch",
    "missing_in_ditto",
    "extra_in_ditto",
    "unresolved_symbol",
]

_ZERO: Final[Decimal] = Decimal("0")
_CASH_TOLERANCE: Final[Decimal] = Decimal("0.01")
_QTY_TOLERANCE: Final[Decimal] = Decimal("0.0001")
_MONEY_Q: Final[Decimal] = Decimal("0.01")
_PRICE_Q: Final[Decimal] = Decimal("0.0001")
_MIN_SHORTHAND_COLS: Final[int] = 2
_SHORTHAND_COST_COLS: Final[int] = 3
_SHORTHAND_NAME_COLS: Final[int] = 4
_CN_TICKER_DIGITS: Final[int] = 6

_SNAP_SYMBOL_COLS: Final[tuple[str, ...]] = (
    "证券代码",
    "股票代码",
    "标的代码",
    "代码",
    "ts_code",
    "symbol",
)
_SNAP_NAME_COLS: Final[tuple[str, ...]] = (
    "证券名称",
    "股票名称",
    "标的名称",
    "名称",
    "name",
)
_SNAP_QTY_COLS: Final[tuple[str, ...]] = (
    "股票余额",
    "当前持仓",
    "持仓数量",
    "证券数量",
    "实际数量",
    "数量",
    "股数",
    "quantity",
)
_SNAP_COST_COLS: Final[tuple[str, ...]] = (
    "成本价",
    "持仓成本",
    "参考成本价",
    "均价",
    "avg_cost",
    "price",
)


@dataclass(frozen=True, slots=True)
class BrokerPositionSnapshotInput:
    """One position line reported by a broker snapshot."""

    symbol_or_id: str
    quantity: Decimal
    avg_cost: Decimal | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class PositionReconciliationDiff:
    """Per-security comparison between Ditto ledger and broker holdings snapshot."""

    status: PositionDiffStatus
    instrument_id: int | None
    symbol: str
    name: str
    ditto_quantity: Decimal
    broker_quantity: Decimal
    delta_quantity: Decimal
    ditto_avg_cost: Decimal | None
    broker_avg_cost: Decimal | None


@dataclass(frozen=True, slots=True)
class ReconciliationAdjustmentDraft:
    """Ready-to-commit ManualEventBody draft proposed to close a reconciliation gap."""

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


@dataclass(frozen=True, slots=True)
class AccountSnapshotReconciliationResult:
    """Structured reconciliation output between Ditto ledger and broker snapshot."""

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
    position_diffs: tuple[PositionReconciliationDiff, ...]
    adjustment_drafts: tuple[ReconciliationAdjustmentDraft, ...]
    warnings: tuple[str, ...]


def _parse_dec(raw: str, *, default: Decimal | None = None) -> Decimal | None:
    cleaned = raw.strip().strip('"').replace(",", "")
    if not cleaned or cleaned in {"--", "-", "N/A", "null"}:
        return default
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return default


def _pick(row: dict[str, str], keys: Sequence[str]) -> str:
    for key in keys:
        val = row.get(key)
        if val is not None and val.strip():
            return val.strip().strip('"')
    return ""


def parse_broker_snapshot_text(
    raw: str | bytes,
) -> tuple[tuple[BrokerPositionSnapshotInput, ...], tuple[str, ...]]:
    """Parse pasted TSV/CSV/XLSX/XLS broker holdings tables into position rows."""
    try:
        text, _encoding = decode_statement_bytes(raw)
    except StatementParseValidationError as exc:
        raise AppCommandError(str(exc)) from exc
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return (), ()

    delim = (
        "\t"
        if lines[0].count("\t") >= lines[0].count(",") and "\t" in lines[0]
        else ","
    )
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    first_row = [cell.strip().strip('"').strip("\u3000") for cell in next(reader, [])]

    has_header = bool(set(first_row) & (set(_SNAP_SYMBOL_COLS) | set(_SNAP_QTY_COLS)))
    positions: list[BrokerPositionSnapshotInput] = []
    warnings: list[str] = []

    if has_header:
        for row_num, cols in enumerate(reader, start=2):
            row_map = {
                first_row[i]: cols[i].strip().strip('"')
                for i in range(min(len(first_row), len(cols)))
                if first_row[i]
            }
            sym = _pick(row_map, _SNAP_SYMBOL_COLS)
            qty_raw = _pick(row_map, _SNAP_QTY_COLS)
            if not sym and not qty_raw:
                continue
            qty = _parse_dec(qty_raw)
            if not sym or qty is None or qty < _ZERO:
                warnings.append(f"第 {row_num} 行持仓快照无法解析, 已跳过")
                continue
            cost = _parse_dec(_pick(row_map, _SNAP_COST_COLS))
            name = _pick(row_map, _SNAP_NAME_COLS) or None
            positions.append(
                BrokerPositionSnapshotInput(
                    symbol_or_id=sym,
                    quantity=qty,
                    avg_cost=cost if cost is not None and cost >= _ZERO else None,
                    name=name,
                )
            )
    else:
        all_rows = [first_row, *([c.strip().strip('"') for c in r] for r in reader)]
        for row_num, cols in enumerate(all_rows, start=1):
            if len(cols) < _MIN_SHORTHAND_COLS or not cols[0]:
                continue
            qty = _parse_dec(cols[1])
            if qty is None or qty < _ZERO:
                warnings.append(f"第 {row_num} 行持仓快照数量无效, 已跳过")
                continue
            cost = _parse_dec(cols[2]) if len(cols) >= _SHORTHAND_COST_COLS else None
            name = cols[3] if len(cols) >= _SHORTHAND_NAME_COLS and cols[3] else None
            positions.append(
                BrokerPositionSnapshotInput(
                    symbol_or_id=cols[0],
                    quantity=qty,
                    avg_cost=cost if cost is not None and cost >= _ZERO else None,
                    name=name,
                )
            )

    return tuple(positions), tuple(warnings)


_LAKE_ID_MIN_DIGITS: Final[int] = 7


def _parse_positive_int(raw: str) -> int | None:
    try:
        parsed = int(raw)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _resolve_symbol_or_id(
    raw_symbol: str,
    *,
    as_of_day: date,
    symbol_resolver: SymbolResolver | None,
) -> int | None:
    cleaned = raw_symbol.strip()
    if symbol_resolver is not None:
        resolved = symbol_resolver(cleaned, as_of_day)
        if resolved is not None:
            return resolved
        # Broker Excel exports frequently strip leading zeros from SZSE tickers
        # (e.g., '000001' -> '1', '002594' -> '2594'). Zero-pad before giving up
        # so stripped tickers are never mis-cast to bogus internal IDs.
        if cleaned.isdigit() and 1 <= len(cleaned) < _CN_TICKER_DIGITS:
            padded = cleaned.zfill(_CN_TICKER_DIGITS)
            resolved_padded = symbol_resolver(padded, as_of_day)
            if resolved_padded is not None:
                return resolved_padded
        # Only accept raw numeric internal IDs when length >= 7 (Lake v2 1_000_001+).
        if cleaned.isdigit() and len(cleaned) >= _LAKE_ID_MIN_DIGITS:
            return _parse_positive_int(cleaned)
        return None
    if cleaned.isdigit():
        return _parse_positive_int(cleaned)
    return None


def _draft_key(revision_scope: str, as_of: str, tag: str, payload: str) -> str:
    digest = sha256(f"{revision_scope}|{as_of}|{tag}|{payload}".encode()).hexdigest()[
        :16
    ]
    return f"reconcile:{as_of}:{tag}:{digest}"


def _classify_position_diff(
    ditto_qty: Decimal,
    broker_qty: Decimal,
) -> PositionDiffStatus:
    delta_qty = broker_qty - ditto_qty
    if abs(delta_qty) <= _QTY_TOLERANCE:
        return "matched"
    if ditto_qty == _ZERO and broker_qty > _ZERO:
        return "missing_in_ditto"
    if broker_qty == _ZERO and ditto_qty > _ZERO:
        return "extra_in_ditto"
    return "qty_mismatch"


def _build_position_draft(
    *,
    revision_scope: str,
    as_of: str,
    diff: PositionReconciliationDiff,
    fallback_market_price: Decimal | None = None,
) -> ReconciliationAdjustmentDraft | None:
    if diff.instrument_id is None:
        raise AppCommandError("cannot build position draft without instrument_id")
    abs_qty = abs(diff.delta_quantity)
    ref_price = (
        diff.broker_avg_cost
        if diff.broker_avg_cost is not None and diff.broker_avg_cost > _ZERO
        else (
            diff.ditto_avg_cost
            if diff.ditto_avg_cost is not None and diff.ditto_avg_cost > _ZERO
            else (
                fallback_market_price
                if fallback_market_price is not None and fallback_market_price > _ZERO
                else _ZERO
            )
        )
    )
    if ref_price <= _ZERO:
        return None
    event_type: Literal["transfer_in", "transfer_out"] = (
        "transfer_in" if diff.delta_quantity > _ZERO else "transfer_out"
    )
    gross_val = (abs_qty * ref_price).quantize(_MONEY_Q, rounding=ROUND_HALF_UP)
    note = (
        f"券商持仓快照对账调账 ({diff.symbol} {diff.name}: "
        f"Ditto {diff.ditto_quantity} -> 券商 {diff.broker_quantity})"
    )
    reason = (
        f"券商多出 {abs_qty} 股 (可能存在漏记送转股/申购中签/转入)"
        if diff.delta_quantity > _ZERO
        else f"Ditto 多出 {abs_qty} 股 (可能存在漏记卖出或证券转出)"
    )
    return ReconciliationAdjustmentDraft(
        draft_id=f"pos-{diff.instrument_id}-{event_type}",
        category="position",
        event_type=event_type,
        trade_date=as_of,
        settlement_date=as_of,
        idempotency_key=_draft_key(
            revision_scope,
            as_of,
            f"pos-{diff.instrument_id}",
            f"{event_type}:{abs_qty}:{ref_price}",
        ),
        instrument_id=diff.instrument_id,
        symbol=diff.symbol,
        quantity=abs_qty,
        price=ref_price.quantize(_PRICE_Q, rounding=ROUND_HALF_UP),
        gross_amount=gross_val,
        flow_position=None,
        note=note,
        reason=reason,
    )


def _build_cash_drafts(
    *,
    revision_scope: str,
    as_of: str,
    cash_delta: Decimal,
) -> list[ReconciliationAdjustmentDraft]:
    if abs(cash_delta) < _CASH_TOLERANCE:
        return []
    abs_cash = abs(cash_delta)
    if cash_delta > _ZERO:
        return [
            ReconciliationAdjustmentDraft(
                draft_id="cash-dividend-or-interest",
                category="cash",
                event_type="interest",
                trade_date=as_of,
                settlement_date=as_of,
                idempotency_key=_draft_key(
                    revision_scope, as_of, "cash-in", str(abs_cash)
                ),
                instrument_id=None,
                symbol=None,
                quantity=_ZERO,
                price=_ZERO,
                gross_amount=abs_cash,
                flow_position=None,
                note=f"券商资金快照对账调增 (疑似漏记利息/现金分红: +{abs_cash} CNY)",
                reason=(
                    f"券商现金较 Ditto 多出 +{abs_cash} CNY, "
                    "常见于未导入季度结息、GC001 逆回购收益或现金分红"
                ),
            ),
            ReconciliationAdjustmentDraft(
                draft_id="cash-deposit-alt",
                category="cash",
                event_type="deposit",
                trade_date=as_of,
                settlement_date=as_of,
                idempotency_key=_draft_key(
                    revision_scope, as_of, "cash-dep", str(abs_cash)
                ),
                instrument_id=None,
                symbol=None,
                quantity=_ZERO,
                price=_ZERO,
                gross_amount=abs_cash,
                flow_position="end_of_day",
                note=f"券商资金快照对账调增 (银证转入补录: +{abs_cash} CNY)",
                reason=(
                    f"若该 +{abs_cash} CNY 属外部银证转入而非投资收益, "
                    "请选择本条以保持 TWR 收益率纯净"
                ),
            ),
        ]
    return [
        ReconciliationAdjustmentDraft(
            draft_id="cash-fee-out",
            category="cash",
            event_type="fee",
            trade_date=as_of,
            settlement_date=as_of,
            idempotency_key=_draft_key(
                revision_scope, as_of, "cash-fee", str(abs_cash)
            ),
            instrument_id=None,
            symbol=None,
            quantity=_ZERO,
            price=_ZERO,
            gross_amount=abs_cash,
            flow_position=None,
            note=f"券商资金快照对账调减 (疑似漏记红利税/过户费/杂费: -{abs_cash} CNY)",
            reason=(
                f"券商现金较 Ditto 少 {abs_cash} CNY, "
                "常见于未录入股息红利差异税或托管杂费"
            ),
        ),
        ReconciliationAdjustmentDraft(
            draft_id="cash-withdrawal-alt",
            category="cash",
            event_type="withdrawal",
            trade_date=as_of,
            settlement_date=as_of,
            idempotency_key=_draft_key(revision_scope, as_of, "cash-wd", str(abs_cash)),
            instrument_id=None,
            symbol=None,
            quantity=_ZERO,
            price=_ZERO,
            gross_amount=abs_cash,
            flow_position="end_of_day",
            note=f"券商资金快照对账调减 (银证转出补录: -{abs_cash} CNY)",
            reason=(
                f"若该 -{abs_cash} CNY 属外部银证转出, 请选择本条以保持 TWR 收益率纯净"
            ),
        ),
    ]


def _resolve_broker_positions(
    items: Sequence[BrokerPositionSnapshotInput],
    *,
    as_of_day: date,
    symbol_resolver: SymbolResolver | None,
) -> tuple[
    dict[int, Decimal],
    dict[int, tuple[str, str | None, Decimal | None]],
    list[PositionReconciliationDiff],
    list[str],
]:
    broker_agg_qty: dict[int, Decimal] = {}
    broker_meta: dict[int, tuple[str, str | None, Decimal | None]] = {}
    unresolved: list[PositionReconciliationDiff] = []
    warnings: list[str] = []

    for item in items:
        iid = _resolve_symbol_or_id(
            item.symbol_or_id,
            as_of_day=as_of_day,
            symbol_resolver=symbol_resolver,
        )
        if iid is None:
            unresolved.append(
                PositionReconciliationDiff(
                    status="unresolved_symbol",
                    instrument_id=None,
                    symbol=item.symbol_or_id,
                    name=item.name or item.symbol_or_id,
                    ditto_quantity=_ZERO,
                    broker_quantity=item.quantity,
                    delta_quantity=item.quantity,
                    ditto_avg_cost=None,
                    broker_avg_cost=item.avg_cost,
                )
            )
            warnings.append(
                f"无法在标的库中解析券商持仓代码 {item.symbol_or_id!r}, "
                "无法自动生成调账草稿"
            )
            continue
        broker_agg_qty[iid] = broker_agg_qty.get(iid, _ZERO) + item.quantity
        broker_meta[iid] = (item.symbol_or_id, item.name, item.avg_cost)

    return broker_agg_qty, broker_meta, unresolved, warnings


def _diff_positions(
    *,
    revision_scope: str,
    as_of: str,
    as_of_day: date,
    ditto_by_id: dict[int, PortfolioPositionSnapshot],
    broker_agg_qty: dict[int, Decimal],
    broker_meta: dict[int, tuple[str, str | None, Decimal | None]],
    lookups: ReconciliationLookups,
) -> tuple[
    list[PositionReconciliationDiff],
    list[ReconciliationAdjustmentDraft],
    list[str],
    int,
    int,
]:
    diffs: list[PositionReconciliationDiff] = []
    drafts: list[ReconciliationAdjustmentDraft] = []
    price_warnings: list[str] = []
    matched = 0
    mismatched = 0
    label_lookup = lookups.label_lookup
    market_price_lookup = lookups.market_price_lookup

    for iid in sorted(set(ditto_by_id.keys()) | set(broker_agg_qty.keys())):
        d_pos = ditto_by_id.get(iid)
        ditto_qty = d_pos.quantity if d_pos is not None else _ZERO
        ditto_cost = d_pos.average_cost if d_pos is not None else None
        broker_qty = broker_agg_qty.get(iid, _ZERO)
        meta = broker_meta.get(iid)
        lookup_pair = label_lookup(iid) if label_lookup is not None else None
        symbol = (lookup_pair[0] if lookup_pair else None) or (
            meta[0] if meta else f"#{iid}"
        )
        name = (lookup_pair[1] if lookup_pair else None) or (
            meta[1] if meta and meta[1] else symbol
        )
        broker_cost = meta[2] if meta else None
        status = _classify_position_diff(ditto_qty, broker_qty)
        if status == "matched":
            matched += 1
        else:
            mismatched += 1
        diff = PositionReconciliationDiff(
            status=status,
            instrument_id=iid,
            symbol=symbol,
            name=name,
            ditto_quantity=ditto_qty,
            broker_quantity=broker_qty,
            delta_quantity=broker_qty - ditto_qty,
            ditto_avg_cost=ditto_cost,
            broker_avg_cost=broker_cost,
        )
        diffs.append(diff)
        if abs(diff.delta_quantity) > _QTY_TOLERANCE:
            fallback_px = (
                market_price_lookup(iid, as_of_day)
                if market_price_lookup is not None
                and (broker_cost is None or broker_cost <= _ZERO)
                and (ditto_cost is None or ditto_cost <= _ZERO)
                else None
            )
            draft = _build_position_draft(
                revision_scope=revision_scope,
                as_of=as_of,
                diff=diff,
                fallback_market_price=fallback_px,
            )
            if draft is not None:
                drafts.append(draft)
            else:
                price_warnings.append(
                    f"持仓 {symbol} 缺少成本价与参考市价, "
                    "需人工补充正数参考价后再入账调账"
                )
    return diffs, drafts, price_warnings, matched, mismatched


def reconcile_account_snapshot(
    *,
    snapshot: PortfolioSnapshot,
    journal_revision: str | None = None,
    broker_cash: Decimal,
    broker_positions: Sequence[BrokerPositionSnapshotInput],
    as_of: str | None = None,
    snapshot_text: str | None = None,
    lookups: ReconciliationLookups | None = None,
) -> AccountSnapshotReconciliationResult:
    """Compare Ditto's rebuilt ledger snapshot against broker holdings & cash."""
    resolved_lookups = lookups if lookups is not None else ReconciliationLookups()
    account_id = snapshot.account_id
    effective_as_of = as_of or snapshot.as_of
    try:
        as_of_day = date.fromisoformat(effective_as_of)
    except ValueError as exc:
        raise AppCommandError(
            f"invalid reconciliation as_of date: {effective_as_of!r}"
        ) from exc
    if broker_cash < _ZERO:
        raise AppCommandError("broker_cash must be non-negative")

    warnings: list[str] = []
    combined_positions = list(broker_positions)
    if snapshot_text and snapshot_text.strip():
        parsed_pos, parse_warns = parse_broker_snapshot_text(snapshot_text)
        combined_positions.extend(parsed_pos)
        warnings.extend(parse_warns)

    broker_agg_qty, broker_meta, unresolved_diffs, resolve_warns = (
        _resolve_broker_positions(
            combined_positions,
            as_of_day=as_of_day,
            symbol_resolver=resolved_lookups.symbol_resolver,
        )
    )
    warnings.extend(resolve_warns)

    revision = snapshot.ledger_hash if journal_revision is None else journal_revision
    revision_scope = f"{account_id}|{revision}"
    ditto_by_id: dict[int, PortfolioPositionSnapshot] = {
        pos.instrument_id: pos for pos in snapshot.positions
    }
    (
        position_diffs,
        adjustment_drafts,
        price_warnings,
        matched_count,
        mismatch_count,
    ) = _diff_positions(
        revision_scope=revision_scope,
        as_of=effective_as_of,
        as_of_day=as_of_day,
        ditto_by_id=ditto_by_id,
        broker_agg_qty=broker_agg_qty,
        broker_meta=broker_meta,
        lookups=resolved_lookups,
    )
    warnings.extend(price_warnings)
    position_diffs.extend(unresolved_diffs)

    ditto_cash_total = snapshot.cash.total.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)
    broker_cash_q = broker_cash.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)
    cash_delta = (broker_cash_q - ditto_cash_total).quantize(
        _MONEY_Q, rounding=ROUND_HALF_UP
    )
    adjustment_drafts.extend(
        _build_cash_drafts(
            revision_scope=revision_scope, as_of=effective_as_of, cash_delta=cash_delta
        )
    )

    reconciled = (
        abs(cash_delta) < _CASH_TOLERANCE
        and mismatch_count == 0
        and len(unresolved_diffs) == 0
    )
    return AccountSnapshotReconciliationResult(
        account_id=account_id,
        ledger_hash=revision,
        as_of=effective_as_of,
        reconciled=reconciled,
        ditto_cash_total=ditto_cash_total,
        broker_cash=broker_cash_q,
        cash_delta=cash_delta,
        matched_count=matched_count,
        mismatch_count=mismatch_count,
        unresolved_count=len(unresolved_diffs),
        position_diffs=tuple(position_diffs),
        adjustment_drafts=tuple(adjustment_drafts),
        warnings=tuple(dict.fromkeys(warnings)),
    )
