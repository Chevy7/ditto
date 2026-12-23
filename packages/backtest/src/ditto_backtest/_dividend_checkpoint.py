"""Validated checkpoint representation for cash dividend accounting."""

import json
from collections.abc import Mapping
from datetime import date
from typing import cast

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.conversions import (
    ShareConversion,
    validate_share_conversions,
)
from ditto_portfolio.accounting.dividends import (
    Distribution,
    DividendBook,
    DividendEntry,
    DividendLot,
    DividendRight,
)

from ditto_backtest._checkpoint_codec import (
    payload_float,
    payload_int,
    payload_mapping,
    payload_required,
    payload_sequence,
    payload_str,
)
from ditto_backtest._json_codec import backtest_json_dumps


def dividend_payload(book: DividendBook) -> dict[str, object]:
    """Use the same JSON primitive representation before and after persistence."""
    payload = cast(dict[str, object], json.loads(backtest_json_dumps(book)))
    # 票 local-003 的可选折算字段在缺省值时省略，升级前的存量 checkpoint
    # 往返序列化保持逐字节一致（state_hash 不漂移）。
    for conversion in cast("list[dict[str, object]]", payload.get("conversions", [])):
        if conversion.get("factor_drift_quanta", 0) == 0:
            conversion.pop("factor_drift_quanta", None)
        if not conversion.get("odd_lot_rounding"):
            conversion.pop("odd_lot_rounding", None)
        if not conversion.get("odd_lot_remainder"):
            conversion.pop("odd_lot_remainder", None)
    return payload


def _event(payload: object) -> Distribution:
    row = payload_mapping(payload)
    # shortcut: 含分红事件的升级前 checkpoint 无法 resume——state_hash 按重序列化
    # 载荷重算，回填默认值必致哈希漂移；缺字段在此响亮失败等价且更诚实，
    # 需要真兼容时引入 payload 版本标记而不是默认值。
    asset_class = payload_str(row, "asset_class")
    if asset_class not in ("stock", "etf"):
        raise ValueError("invalid distribution asset class")
    return Distribution(
        instrument_id=InstrumentId(payload_int(row, "instrument_id")),
        record_date=date.fromisoformat(payload_str(row, "record_date")),
        ex_date=date.fromisoformat(payload_str(row, "ex_date")),
        pay_date=date.fromisoformat(payload_str(row, "pay_date"))
        if payload_required(row, "pay_date") is not None
        else None,
        gross_per_share=payload_float(row, "gross_per_share"),
        announcement_date=date.fromisoformat(payload_str(row, "announcement_date")),
        source_snapshot_id=payload_str(row, "source_snapshot_id"),
        source_ticker=payload_str(row, "source_ticker"),
        share_ratio=payload_float(row, "share_ratio"),
        listing_date=date.fromisoformat(payload_str(row, "listing_date"))
        if payload_required(row, "listing_date") is not None
        else None,
        taxable_share_income=payload_float(row, "taxable_share_income"),
        share_tax_basis=payload_str(row, "share_tax_basis"),
        asset_class=asset_class,
    )


def _conversion(payload: object) -> ShareConversion:
    row = payload_mapping(payload)
    return ShareConversion(
        instrument_id=InstrumentId(payload_int(row, "instrument_id")),
        effective_date=date.fromisoformat(payload_str(row, "effective_date")),
        ratio=payload_float(row, "ratio"),
        announcement_date=date.fromisoformat(payload_str(row, "announcement_date")),
        source_snapshot_id=payload_str(row, "source_snapshot_id"),
        source_ticker=payload_str(row, "source_ticker"),
        rounding_note=payload_str(row, "rounding_note"),
        # 票 local-003 可选字段：存量 checkpoint 缺列时按缺省值恢复。
        # 分界：缺省值与「字段不存在时的既有行为」逐位等价（0 漂移/无碎份
        # 规则）且序列化端同步省略缺省值、state_hash 不漂移时才可回填；
        # 缺省会改变语义的字段必须走 payload 版本标记（见 _event 裁决）。
        factor_drift_quanta=_optional_int(row, "factor_drift_quanta"),
        odd_lot_rounding=_optional_str(row, "odd_lot_rounding"),
        odd_lot_remainder=_optional_str(row, "odd_lot_remainder"),
    )


def _optional_int(row: Mapping[str, object], key: str) -> int:
    """Read an optional non-negative integer checkpoint field."""
    if key not in row:
        return 0
    return payload_int(row, key)


def _optional_str(row: Mapping[str, object], key: str) -> str:
    """Read an optional string checkpoint field."""
    if key not in row:
        return ""
    return payload_str(row, key)


def dividend_from_payload(payload: object) -> DividendBook:
    """Reject malformed amounts, holdings and flags at the persistence boundary."""
    data = payload_mapping(payload)
    lots: list[DividendLot] = []
    for item in payload_sequence(data, "lots"):
        row = payload_mapping(item)
        lots.append(
            DividendLot(
                InstrumentId(payload_int(row, "instrument_id")),
                date.fromisoformat(payload_str(row, "acquired")),
                payload_int(row, "quantity"),
                date.fromisoformat(payload_str(row, "available_from"))
                if payload_required(row, "available_from") is not None
                else None,
            )
        )
    rights: list[DividendRight] = []
    for item in payload_sequence(data, "rights"):
        row = payload_mapping(item)
        accrued, paid = payload_required(row, "accrued"), payload_required(row, "paid")
        if type(accrued) is not bool or type(paid) is not bool:
            raise ValueError("invalid dividend state flags")
        rights.append(
            DividendRight(
                _event(payload_required(row, "event")),
                date.fromisoformat(payload_str(row, "acquired")),
                payload_int(row, "quantity"),
                payload_int(row, "remaining"),
                accrued,
                paid,
            )
        )
    entries: list[DividendEntry] = []
    for item in payload_sequence(data, "entries"):
        row = payload_mapping(item)
        entries.append(
            DividendEntry(
                payload_str(row, "event_id"),
                payload_str(row, "day"),
                payload_str(row, "kind"),
                payload_float(row, "amount"),
                payload_int(row, "quantity"),
                payload_str(row, "acquired"),
            )
        )
    book = DividendBook(
        events=tuple(_event(item) for item in payload_sequence(data, "events")),
        lots=tuple(lots),
        rights=tuple(rights),
        entries=tuple(entries),
        conversions=tuple(
            _conversion(item) for item in payload_sequence(data, "conversions")
        ),
        tax_payable=payload_float(data, "tax_payable"),
        closed_day=payload_str(data, "closed_day"),
        settled_day=payload_str(data, "settled_day"),
    )
    if (
        book.tax_payable < 0
        or any(lot.quantity <= 0 or lot.instrument_id <= 0 for lot in lots)
        or any(
            r.quantity <= 0
            or not 0 <= r.remaining <= r.quantity
            or (r.paid and not r.accrued)
            or r.acquired > r.event.record_date
            for r in rights
        )
    ):
        raise ValueError("invalid dividend checkpoint holdings or tax")
    for day in (book.closed_day, book.settled_day):
        if day and date.fromisoformat(day).isoformat() != day:
            raise ValueError("invalid dividend checkpoint date")
    DividendBook.start(book.events)
    validate_share_conversions(book.conversions)
    return book
