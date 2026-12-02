"""Typed, JSON-safe execution-audit history for exact checkpoint resume."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from types import MappingProxyType
from typing import cast

import orjson
from ditto_execution.trade_builder import TradeRecord
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_kernel.strategy import RiskScope
from ditto_portfolio.accounting import (
    AccountView,
    CashBook,
    FillEvent,
    Position,
)
from ditto_portfolio.accounting.dividends import Distribution, DividendBook
from ditto_risk.post_trade import RiskActionType, RiskSeverity

from ditto_backtest._account_checkpoint import BacktestAccountStateSnapshot
from ditto_backtest._checkpoint_codec import (
    finite_float,
    optional_finite_float,
    payload_float,
    payload_int,
    payload_mapping,
    payload_optional_float,
    payload_optional_int,
    payload_optional_str,
    payload_sequence,
    payload_str,
    require_exact_keys,
)
from ditto_backtest.audit.records import (
    PreTradeDecisionRecord,
    RiskScanRecord,
)

__all__ = ["ExecutionAuditStateSnapshot"]


_AUDIT_COLLECTIONS = (
    "closed_trades",
    "daily_snapshots",
    "fills",
    "pre_trade_log",
    "risk_log",
)


@dataclass(frozen=True)
class ExecutionAuditStateSnapshot:
    """All append-only audit inputs needed to rebuild a full-run report."""

    fills: tuple[FillEvent, ...] = ()
    daily_snapshots: tuple[tuple[str, BacktestAccountStateSnapshot], ...] = ()
    closed_trades: tuple[TradeRecord, ...] = ()
    risk_log: tuple[RiskScanRecord, ...] = ()
    pre_trade_log: tuple[PreTradeDecisionRecord, ...] = ()
    target_turnover: tuple[tuple[str, float], ...] = ()

    @classmethod
    def capture(
        cls,
        *,
        fills: tuple[FillEvent, ...],
        daily_snapshots: tuple[tuple[str, AccountView], ...],
        closed_trades: tuple[TradeRecord, ...],
        risk_log: tuple[RiskScanRecord, ...],
        pre_trade_log: tuple[PreTradeDecisionRecord, ...],
        target_turnover: tuple[tuple[str, float], ...] = (),
    ) -> ExecutionAuditStateSnapshot:
        """Copy one collector's append-only history into immutable DTOs."""
        return cls(
            fills=fills,
            daily_snapshots=tuple(
                (trade_date, BacktestAccountStateSnapshot.from_account_view(view))
                for trade_date, view in daily_snapshots
            ),
            closed_trades=closed_trades,
            risk_log=risk_log,
            pre_trade_log=pre_trade_log,
            target_turnover=target_turnover,
        )

    def to_daily_snapshots(self) -> tuple[tuple[str, AccountView], ...]:
        """Rebuild immutable AccountView history in its original order."""
        return tuple(
            (trade_date, _account_view_from_snapshot(snapshot))
            for trade_date, snapshot in self.daily_snapshots
        )

    def _encoded(self, encoding: str | None) -> bytes:
        # Each temporary row dictionary can be released before encoding the next.
        return orjson.dumps(
            {
                **({"dividend_history_encoding": encoding} if encoding else {}),
                **(
                    {"target_turnover": dict(self.target_turnover)}
                    if self.target_turnover
                    else {}
                ),
                "closed_trades": _encoded_rows(
                    _trade_to_payload(item) for item in self.closed_trades
                ),
                "daily_snapshots": _encoded_rows(
                    _daily_payloads(self.daily_snapshots, encoding)
                ),
                "fills": _encoded_rows(_fill_to_payload(item) for item in self.fills),
                "pre_trade_log": _encoded_rows(
                    _pre_trade_to_payload(item) for item in self.pre_trade_log
                ),
                "risk_log": _encoded_rows(
                    _risk_to_payload(item) for item in self.risk_log
                ),
            },
            option=orjson.OPT_SORT_KEYS,
        )

    def to_payload(self, *, compact: bool = True) -> dict[str, object]:
        """Return the same primitive payload as the on-disk representation."""
        return orjson.loads(self._encoded("insertions-v2" if compact else None))

    def to_json(self) -> str:
        """Serialize audit history with deterministic object-key ordering."""
        return self._encoded("insertions-v2").decode()

    @classmethod
    def from_payload(cls, payload: object) -> ExecutionAuditStateSnapshot:
        """Strictly decode every V2 audit-history collection."""
        data = payload_mapping(payload)
        for key in _AUDIT_COLLECTIONS:
            if key not in data:
                msg = f"checkpoint audit field {key!r} is required"
                raise ValueError(msg)
        return cls(
            fills=tuple(
                _fill_from_payload(item) for item in payload_sequence(data, "fills")
            ),
            daily_snapshots=tuple(_daily_snapshots_from_payload(data)),
            closed_trades=tuple(
                _trade_from_payload(item)
                for item in payload_sequence(data, "closed_trades")
            ),
            risk_log=tuple(
                _risk_from_payload(item) for item in payload_sequence(data, "risk_log")
            ),
            pre_trade_log=tuple(
                _pre_trade_from_payload(item)
                for item in payload_sequence(data, "pre_trade_log")
            ),
            target_turnover=_target_turnover_from_payload(data),
        )

    @classmethod
    def from_json(cls, payload_json: str) -> ExecutionAuditStateSnapshot:
        """Deserialize canonical audit-history JSON."""
        return cls.from_payload(cast(object, orjson.loads(payload_json)))

    @staticmethod
    def verify_canonical_json(payload_json: str) -> None:
        """Verify each row while retaining only the previous expanded account."""
        data = payload_mapping(orjson.loads(payload_json))
        encoding = payload_optional_str(data, "dividend_history_encoding")
        keys = (
            (*_AUDIT_COLLECTIONS, "dividend_history_encoding")
            if encoding
            else _AUDIT_COLLECTIONS
        )
        if "target_turnover" in data:
            keys = (*keys, "target_turnover")
            _verify_row(
                data["target_turnover"], dict(_target_turnover_from_payload(data))
            )
        require_exact_keys(data, keys, subject="canonical audit history")
        if orjson.dumps(data, option=orjson.OPT_SORT_KEYS).decode() != payload_json:
            raise ValueError("checkpoint audit history JSON is not canonical")
        _verify_records(data, "closed_trades", _trade_from_payload, _trade_to_payload)
        _verify_records(data, "fills", _fill_from_payload, _fill_to_payload)
        _verify_records(
            data, "pre_trade_log", _pre_trade_from_payload, _pre_trade_to_payload
        )
        _verify_records(data, "risk_log", _risk_from_payload, _risk_to_payload)
        rows = _daily_payloads(_daily_snapshots_from_payload(data), encoding)
        for raw, rebuilt in zip(
            payload_sequence(data, "daily_snapshots"), rows, strict=True
        ):
            _verify_row(raw, rebuilt)

    @classmethod
    def from_canonical_json(cls, payload_json: str) -> ExecutionAuditStateSnapshot:
        """Decode only the one canonical JSON representation used for hashing."""
        data = payload_mapping(orjson.loads(payload_json))
        encoding = payload_optional_str(data, "dividend_history_encoding")
        snapshot = cls.from_payload(data)
        del data
        canonical = snapshot._encoded(encoding).decode()
        if canonical != payload_json:
            raise ValueError("checkpoint audit history JSON is not canonical")
        return snapshot


def _target_turnover_from_payload(
    data: Mapping[str, object],
) -> tuple[tuple[str, float], ...]:
    rows = payload_mapping(data.get("target_turnover", {}))
    series = tuple((day, payload_float(rows, day)) for day in sorted(rows))
    if "target_turnover" in data and not series:
        raise ValueError("empty checkpoint target turnover must be omitted")
    for day, value in series:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("checkpoint target turnover requires an ISO trade date")
        if value < 0:
            raise ValueError("checkpoint target turnover must be non-negative")
    return series


def _daily_payloads(
    days: Iterable[tuple[str, BacktestAccountStateSnapshot]], encoding: str | None
) -> Iterator[dict[str, object]]:
    prior = DividendBook()
    previous: tuple[Distribution, ...] = ()
    for trade_date, account in days:
        book = account.dividends
        stored_account = account
        row: dict[str, object] = {"trade_date": trade_date}
        if encoding and previous and len(previous) <= len(book.events):
            retained = 0
            insertions: list[int] = []
            for index, event in enumerate(book.events):
                if retained < len(previous) and _same_record(previous[retained], event):
                    retained += 1
                else:
                    insertions.append(index)
            if retained == len(previous):
                row["event_insertions"] = insertions
                stored_account = replace(
                    account,
                    dividends=replace(
                        book, events=tuple(book.events[i] for i in insertions)
                    ),
                )
        if encoding == "insertions-v2":
            entries = _shared_prefix(prior.entries, book.entries)
            rights = _shared_prefix(prior.rights, book.rights)
            if entries:
                row["entry_prefix"] = entries
            if rights:
                row["right_prefix"] = rights
            if entries or rights:
                stored_account = replace(
                    stored_account,
                    dividends=replace(
                        stored_account.dividends,
                        entries=book.entries[entries:],
                        rights=book.rights[rights:],
                    ),
                )
        row["account"] = stored_account.to_payload()
        yield row
        previous = book.events
        prior = book


def _verify_row(raw: object, rebuilt: dict[str, object]) -> None:
    if orjson.dumps(raw, option=orjson.OPT_SORT_KEYS) != orjson.dumps(
        rebuilt, option=orjson.OPT_SORT_KEYS
    ):
        raise ValueError("checkpoint audit history JSON is not canonical")


def _verify_records[T](
    data: Mapping[str, object],
    key: str,
    decode: Callable[[object], T],
    encode: Callable[[T], dict[str, object]],
) -> None:
    for raw in payload_sequence(data, key):
        _verify_row(raw, encode(decode(raw)))


def _same_record(left: object, right: object) -> bool:
    # Signed zeros compare equal in Python but have different account hashes.
    return left is right or (
        left == right and orjson.dumps(left) == orjson.dumps(right)
    )


def _shared_prefix[T](previous: tuple[T, ...], current: tuple[T, ...]) -> int:
    if previous is current:
        return len(current)
    for index, (left, right) in enumerate(zip(previous, current, strict=False)):
        if not _same_record(left, right):
            return index
    return min(len(previous), len(current))


def _encoded_rows(rows: Iterable[dict[str, object]]) -> list[orjson.Fragment]:
    return [
        orjson.Fragment(orjson.dumps(row, option=orjson.OPT_SORT_KEYS)) for row in rows
    ]


def _account_view_from_snapshot(snapshot: BacktestAccountStateSnapshot) -> AccountView:
    positions = {
        item.instrument_id: Position(
            instrument_id=item.instrument_id,
            quantity=item.quantity,
            available_quantity=item.available_quantity,
            average_cost=item.average_cost,
            market_value=item.market_value,
            unrealized_pnl=item.unrealized_pnl,
            realized_pnl=item.realized_pnl,
            total_fees=item.total_fees,
        )
        for item in snapshot.positions
    }
    return AccountView(
        positions=MappingProxyType(positions),
        cash=CashBook(
            available=snapshot.cash_available,
            settled=snapshot.cash_settled,
            frozen=snapshot.cash_frozen,
        ),
        total_value=snapshot.total_value,
        nav=snapshot.nav,
        exposure=snapshot.exposure,
        dividends=snapshot.dividends,
    )


def _fill_to_payload(fill: FillEvent) -> dict[str, object]:
    return {
        "correlation_id": fill.correlation_id,
        "cumulative_quantity": fill.cumulative_quantity,
        "direction": fill.direction.value,
        "event_time": fill.event_time.isoformat(),
        "fee": finite_float(fill.fee, "fee"),
        "fill_id": fill.fill_id,
        "fill_price": finite_float(fill.fill_price, "fill_price"),
        "filled_quantity": fill.filled_quantity,
        "instrument_id": int(fill.instrument_id),
        "leaves_quantity": fill.leaves_quantity,
        "order_id": fill.order_id,
        "slippage": finite_float(fill.slippage, "slippage"),
    }


def _fill_from_payload(payload: object) -> FillEvent:
    data = payload_mapping(payload)
    _require_keys(
        data,
        (
            "correlation_id",
            "cumulative_quantity",
            "direction",
            "event_time",
            "fee",
            "fill_id",
            "fill_price",
            "filled_quantity",
            "instrument_id",
            "leaves_quantity",
            "order_id",
            "slippage",
        ),
    )
    return FillEvent(
        fill_id=payload_str(data, "fill_id"),
        order_id=payload_str(data, "order_id"),
        instrument_id=InstrumentId(payload_int(data, "instrument_id")),
        direction=OrderSide(payload_str(data, "direction")),
        filled_quantity=payload_int(data, "filled_quantity"),
        fill_price=payload_float(data, "fill_price"),
        fee=payload_float(data, "fee"),
        slippage=payload_float(data, "slippage"),
        event_time=_payload_datetime(data, "event_time"),
        cumulative_quantity=payload_int(data, "cumulative_quantity"),
        leaves_quantity=payload_int(data, "leaves_quantity"),
        correlation_id=payload_optional_str(data, "correlation_id"),
    )


def _trade_to_payload(trade: TradeRecord) -> dict[str, object]:
    return {
        "direction": trade.direction.value,
        "entry_date": trade.entry_date,
        "entry_order_ids": list(trade.entry_order_ids),
        "entry_price": finite_float(trade.entry_price, "entry_price"),
        "exit_date": trade.exit_date,
        "exit_order_ids": list(trade.exit_order_ids),
        "exit_price": optional_finite_float(trade.exit_price, "exit_price"),
        "fees": finite_float(trade.fees, "fees"),
        "gross_pnl": optional_finite_float(trade.gross_pnl, "gross_pnl"),
        "holding_days": trade.holding_days,
        "instrument_id": int(trade.instrument_id),
        "net_pnl": optional_finite_float(trade.net_pnl, "net_pnl"),
        "quantity": trade.quantity,
        "return_pct": optional_finite_float(trade.return_pct, "return_pct"),
        "trade_id": trade.trade_id,
    }


def _trade_from_payload(payload: object) -> TradeRecord:
    data = payload_mapping(payload)
    _require_keys(
        data,
        (
            "direction",
            "entry_date",
            "entry_order_ids",
            "entry_price",
            "exit_date",
            "exit_order_ids",
            "exit_price",
            "fees",
            "gross_pnl",
            "holding_days",
            "instrument_id",
            "net_pnl",
            "quantity",
            "return_pct",
            "trade_id",
        ),
    )
    return TradeRecord(
        trade_id=payload_str(data, "trade_id"),
        instrument_id=InstrumentId(payload_int(data, "instrument_id")),
        direction=OrderSide(payload_str(data, "direction")),
        entry_date=_payload_date_str(data, "entry_date"),
        exit_date=_payload_optional_date_str(data, "exit_date"),
        entry_price=payload_float(data, "entry_price"),
        exit_price=payload_optional_float(data, "exit_price"),
        quantity=payload_int(data, "quantity"),
        gross_pnl=payload_optional_float(data, "gross_pnl"),
        fees=payload_float(data, "fees"),
        net_pnl=payload_optional_float(data, "net_pnl"),
        holding_days=_optional_int(data, "holding_days"),
        return_pct=payload_optional_float(data, "return_pct"),
        entry_order_ids=_string_tuple(data, "entry_order_ids"),
        exit_order_ids=_string_tuple(data, "exit_order_ids"),
    )


def _risk_to_payload(record: RiskScanRecord) -> dict[str, object]:
    return {
        "action_taken": RiskActionType(record.action_taken).value,
        "current_value": finite_float(record.current_value, "current_value"),
        "detail": record.detail,
        "instrument_id": (
            None if record.instrument_id is None else int(record.instrument_id)
        ),
        "rule_id": record.rule_id,
        "scope": RiskScope(record.scope).value,
        "severity": RiskSeverity(record.severity).value,
        "threshold": finite_float(record.threshold, "threshold"),
        "trade_date": record.trade_date,
    }


def _risk_from_payload(payload: object) -> RiskScanRecord:
    data = payload_mapping(payload)
    _require_keys(
        data,
        (
            "action_taken",
            "current_value",
            "detail",
            "instrument_id",
            "rule_id",
            "scope",
            "severity",
            "threshold",
            "trade_date",
        ),
    )
    instrument_id = data.get("instrument_id")
    if instrument_id is not None and type(instrument_id) is not int:
        raise ValueError("checkpoint risk instrument_id must be an integer or null")
    return RiskScanRecord(
        trade_date=_payload_date_str(data, "trade_date"),
        rule_id=payload_str(data, "rule_id"),
        instrument_id=(None if instrument_id is None else InstrumentId(instrument_id)),
        scope=RiskScope(payload_str(data, "scope")),
        severity=RiskSeverity(payload_str(data, "severity")),
        action_taken=RiskActionType(payload_str(data, "action_taken")),
        detail=payload_str(data, "detail"),
        current_value=payload_float(data, "current_value"),
        threshold=payload_float(data, "threshold"),
    )


def _pre_trade_to_payload(record: PreTradeDecisionRecord) -> dict[str, object]:
    return {
        "check_sequence": list(record.check_sequence),
        "decision": record.decision,
        "direction": record.direction,
        "final_quantity": record.final_quantity,
        "instrument_id": int(record.instrument_id),
        "order_id": record.order_id,
        "original_quantity": record.original_quantity,
        "reason": record.reason,
        "trade_date": record.trade_date,
    }


def _pre_trade_from_payload(payload: object) -> PreTradeDecisionRecord:
    data = payload_mapping(payload)
    _require_keys(
        data,
        (
            "check_sequence",
            "decision",
            "direction",
            "final_quantity",
            "instrument_id",
            "order_id",
            "original_quantity",
            "reason",
            "trade_date",
        ),
    )
    return PreTradeDecisionRecord(
        trade_date=_payload_date_str(data, "trade_date"),
        order_id=payload_str(data, "order_id"),
        instrument_id=InstrumentId(payload_int(data, "instrument_id")),
        direction=payload_str(data, "direction"),
        original_quantity=payload_int(data, "original_quantity"),
        final_quantity=payload_int(data, "final_quantity"),
        decision=payload_str(data, "decision"),
        reason=payload_optional_str(data, "reason"),
        check_sequence=_string_tuple(data, "check_sequence"),
    )


def _daily_snapshots_from_payload(
    data: Mapping[str, object],
) -> Iterator[tuple[str, BacktestAccountStateSnapshot]]:
    """Restore the exact declaration order observed in each account view."""
    compact = "dividend_history_encoding" in data
    if compact and data["dividend_history_encoding"] not in (
        "insertions-v1",
        "insertions-v2",
    ):
        raise ValueError("unknown audit dividend history encoding")
    previous: tuple[Distribution, ...] = ()
    known: dict[str, Distribution] = {}
    prior_book: DividendBook | None = None
    previous_day = ""
    for raw in payload_sequence(data, "daily_snapshots"):
        row = payload_mapping(raw)
        day, account = _daily_snapshot_from_payload(row)
        if day <= previous_day or date.fromisoformat(day).isoformat() != day:
            raise ValueError("account dates must be canonical and strictly increasing")
        previous_day = day
        events = account.dividends.events
        if "event_insertions" in row:
            indices = payload_sequence(row, "event_insertions")
            if not compact or not previous or len(indices) != len(events):
                raise ValueError("invalid dividend event insertions")
            merged: list[Distribution] = []
            cursor = 0
            for added, (index, event) in enumerate(zip(indices, events, strict=True)):
                if type(index) is not int or not cursor <= index - added <= len(
                    previous
                ):
                    raise ValueError("invalid dividend event insertion position")
                if not _same_record(known.setdefault(event.identity, event), event):
                    raise ValueError(f"conflicting dividend revision: {event.identity}")
                stop = index - added
                merged.extend(previous[cursor:stop])
                merged.append(event)
                cursor = stop
            if indices:
                merged.extend(previous[cursor:])
            events = tuple(merged) if indices else previous
            account = replace(
                account, dividends=replace(account.dividends, events=events)
            )
        else:
            known = {event.identity: event for event in events}
        account = _restore_ledger(
            row, account, prior_book, data.get("dividend_history_encoding")
        )
        previous = events
        prior_book = account.dividends
        yield day, account


def _restore_ledger(
    row: Mapping[str, object],
    account: BacktestAccountStateSnapshot,
    prior: DividendBook | None,
    encoding: object,
) -> BacktestAccountStateSnapshot:
    if "entry_prefix" not in row and "right_prefix" not in row:
        return account
    if prior is None or encoding != "insertions-v2":
        raise ValueError("invalid dividend history prefix")
    return replace(
        account,
        dividends=replace(
            account.dividends,
            entries=_restore_prefix(
                row, "entry_prefix", prior.entries, account.dividends.entries
            ),
            rights=_restore_prefix(
                row, "right_prefix", prior.rights, account.dividends.rights
            ),
        ),
    )


def _restore_prefix[T](
    row: Mapping[str, object], key: str, previous: tuple[T, ...], suffix: tuple[T, ...]
) -> tuple[T, ...]:
    if key not in row:
        return suffix
    size = row[key]
    if type(size) is not int or not 0 < size <= len(previous):
        raise ValueError(f"invalid dividend history prefix: {key}")
    return previous[:size] + suffix


def _daily_snapshot_from_payload(
    payload: object,
) -> tuple[str, BacktestAccountStateSnapshot]:
    data = payload_mapping(payload)
    _require_keys(data, ("account", "trade_date"))
    account = payload_mapping(data["account"])
    _require_keys(
        account,
        (
            "cash_available",
            "cash_frozen",
            "cash_settled",
            "exposure",
            "nav",
            "positions",
            "total_value",
            "dividends",
        ),
    )
    for position in payload_sequence(account, "positions"):
        _require_keys(
            position,
            (
                "available_quantity",
                "average_cost",
                "instrument_id",
                "market_value",
                "quantity",
                "realized_pnl",
                "total_fees",
                "unrealized_pnl",
            ),
        )
    return (
        _payload_date_str(data, "trade_date"),
        BacktestAccountStateSnapshot.from_payload(account),
    )


def _payload_datetime(data: object, key: str) -> datetime:
    try:
        return datetime.fromisoformat(payload_str(payload_mapping(data), key))
    except ValueError:
        raise ValueError(f"checkpoint field {key!r} must be ISO datetime") from None


def _payload_date_str(data: object, key: str) -> str:
    value = payload_str(payload_mapping(data), key)
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"checkpoint field {key!r} must be ISO date") from None
    return value


def _payload_optional_date_str(data: object, key: str) -> str | None:
    value = payload_optional_str(payload_mapping(data), key)
    if value is None:
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"checkpoint field {key!r} must be ISO date or null") from None
    return value


def _optional_int(data: object, key: str) -> int | None:
    mapping = payload_mapping(data)
    if mapping.get(key) is None:
        return None
    return payload_optional_int(mapping, key)


def _string_tuple(data: object, key: str) -> tuple[str, ...]:
    values = payload_sequence(payload_mapping(data), key)
    if any(not isinstance(item, str) for item in values):
        raise ValueError(f"checkpoint field {key!r} must contain only strings")
    return cast(tuple[str, ...], values)


def _require_keys(payload: object, keys: tuple[str, ...]) -> None:
    data = payload_mapping(payload)
    missing = tuple(key for key in keys if key not in data)
    if missing:
        raise ValueError(f"checkpoint audit record is missing fields: {missing!r}")
