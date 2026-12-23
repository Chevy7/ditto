"""Pluggable broker statement parser protocol, Ditto CSV, and Tonghuashun parser."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from typing import Final, Literal, Protocol

from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import (
    AccountEventSource,
    AccountEventType,
    FlowPosition,
)
from python_calamine import CalamineWorkbook

from ditto_execution.errors import ExecutionError

__all__ = [
    "CB_CONVERSION_TAG",
    "BrokerTemplate",
    "DittoStandardCsvParser",
    "ParsedStatementEvent",
    "ParsedStatementItem",
    "StatementFormat",
    "StatementParseError",
    "StatementParseResult",
    "StatementParseValidationError",
    "StatementParser",
    "StatementParserFormat",
    "SymbolResolver",
    "TonghuashunStatementParser",
    "build_reference_symbol_resolver",
    "compute_statement_row_fingerprint",
    "decode_statement_bytes",
    "parse_account_statement",
    "parse_statement",
]


class StatementParseValidationError(ExecutionError):
    """Raised when a broker statement payload violates format or domain rules."""


CB_CONVERSION_TAG: Final[str] = "可转债转股"


type StatementFormat = Literal["ditto_csv", "tonghuashun"]
type BrokerTemplate = Literal[
    "ditto_csv",
    "tonghuashun",
    "eastmoney",
    "huatai",
    "citic",
    "cms",
]
type StatementParserFormat = Literal[
    "auto",
    "ditto_csv",
    "tonghuashun",
    "eastmoney",
    "huatai",
    "citic",
    "cms",
]
type SymbolResolver = Callable[[str, date | None], int | None]

_XLSX_MAGIC: Final[bytes] = b"PK\x03\x04"
_XLS_MAGIC: Final[bytes] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_REPO_SYMBOL_PREFIXES: Final[tuple[str, ...]] = (
    "204001",
    "204002",
    "204003",
    "204004",
    "204007",
    "204014",
    "204028",
    "131810",
    "131811",
    "131800",
    "131801",
    "131809",
)
_SKIP_INFO_OP_KEYWORDS: Final[tuple[str, ...]] = (
    "新股申购",
    "新股配号",
    "配号",
    "转债申购",
    "可转债申购",
    "发债申购",
    "申购配号",
    "融券回购",
    "拆出质押",
    "回购拆出",
    "质押式回购拆出",
    "国债逆回购拆出",
    "逆回购拆出",
    "融券回购拆出",
)
_GC001_MATURE_KEYWORDS: Final[tuple[str, ...]] = (
    "拆出质押购回",
    "质押式回购购回",
    "逆回购到期",
    "国债逆回购到期",
    "质押回购到期",
    "回购到期",
    "回购购回",
    "回购利息",
    "逆回购利息",
    "融券购回",
)
_CB_CONVERT_KEYWORDS: Final[tuple[str, ...]] = (
    "转债转股",
    "可转债转股",
    "债转股",
    "债券转股",
)
_CB_BUY_KEYWORDS: Final[tuple[str, ...]] = (
    "可转债买入",
    "转债买入",
    "债券买入",
    "转债中签",
    "可转债中签",
    "转债中签缴款",
    "可转债缴款",
)
_CB_SELL_KEYWORDS: Final[tuple[str, ...]] = (
    "可转债卖出",
    "转债卖出",
    "债券卖出",
)
_IPO_BUY_KEYWORDS: Final[tuple[str, ...]] = (
    "新股中签缴款",
    "新股缴款",
    "新股中签",
    "中签缴款",
    "新股入账",
    "新股上市",
)

_MONEY_Q: Final[Decimal] = Decimal("0.01")
_PRICE_Q: Final[Decimal] = Decimal("0.0001")
_ZERO: Final[Decimal] = Decimal("0")
_MIN_QUOTED_LEN: Final[int] = 2
_MIN_TAB_DELIM: Final[int] = 2
_MIN_HEADER_COLS: Final[int] = 2
_MIN_THS_SIG_COLS: Final[int] = 3
_CN_EXCHANGE_SUFFIX_BY_LEAD: Final[dict[str, str]] = {
    "5": ".SH",
    "6": ".SH",
    "9": ".SH",
    "0": ".SZ",
    "1": ".SZ",
    "2": ".SZ",
    "3": ".SZ",
    "4": ".BJ",
    "8": ".BJ",
}

_CSV_EXECUTED_AT_COLUMNS: Final[tuple[str, ...]] = (
    "executed_at",
    "成交时间",
    "成交时刻",
    "委托成交时间",
    "发生时间",
)
_HMS_RE: Final = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_COMPACT_HMS_RE: Final = re.compile(r"^(\d{2})(\d{2})(\d{2})$")
_DT_TIME_SUFFIX_RE: Final = re.compile(
    r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}[T\s]+(\d{1,2}:\d{2}(?::\d{2})?)$"
)
_COMPACT_DATE_RE: Final = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_SEP_DATE_RE: Final = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_EXCEL_FORMULA_RE: Final = re.compile(r'^="?(.*?)"?$')
_PREFIXED_SYMBOL_RE: Final = re.compile(r"^(SH|SZ|BJ|OF)(\d{6})$", re.IGNORECASE)
_SIX_DIGIT_RE: Final = re.compile(r"^\d{6}$")

_THS_DATE_COLS: Final[tuple[str, ...]] = (
    "成交日期",
    "交割日期",
    "发生日期",
    "交收日期",
    "业务日期",
    "日期",
)
_THS_TIME_COLS: Final[tuple[str, ...]] = (
    "成交时间",
    "成交时刻",
    "委托时间",
    "发生时间",
)
_THS_SYMBOL_COLS: Final[tuple[str, ...]] = (
    "证券代码",
    "股票代码",
    "标的代码",
    "代码",
)
_THS_NAME_COLS: Final[tuple[str, ...]] = (
    "证券名称",
    "股票名称",
    "标的名称",
    "名称",
)
_THS_OP_COLS: Final[tuple[str, ...]] = (
    "业务名称",
    "业务标志",
    "业务类型",
    "业务摘要",
    "买卖标志",
    "操作",
    "业务类别",
    "买卖方向",
    "摘要",
)
_THS_QTY_COLS: Final[tuple[str, ...]] = (
    "成交数量",
    "成交股数",
    "发生数量",
    "发生股数",
    "数量",
    "股数",
)
_THS_PRICE_COLS: Final[tuple[str, ...]] = (
    "成交均价",
    "成交价格",
    "成交价",
    "价格",
)
_THS_GROSS_COLS: Final[tuple[str, ...]] = (
    "成交金额",
    "发生金额",
    "清算金额",
    "金额",
)
_THS_COMM_COLS: Final[tuple[str, ...]] = (
    "佣金",
    "手续费",
    "净佣金",
    "交易佣金",
)
_THS_STAMP_COLS: Final[tuple[str, ...]] = ("印花税",)
_THS_OTHER_FEE_COLS: Final[tuple[str, ...]] = (
    "过户费",
    "其他杂费",
    "其他费",
    "经手费",
    "证管费",
    "其他费用",
)
_THS_ORDER_COLS: Final[tuple[str, ...]] = (
    "合同编号",
    "合同号",
    "委托编号",
    "委托号",
    "申请编号",
    "成交编号",
)
_THS_NOTE_COLS: Final[tuple[str, ...]] = ("备注", "说明")

_THS_SIGNATURE_HEADERS: Final[frozenset[str]] = frozenset(
    {
        *_THS_DATE_COLS,
        *_THS_SYMBOL_COLS,
        *_THS_OP_COLS,
        *_THS_QTY_COLS,
        *_THS_GROSS_COLS,
    }
)

_THS_OP_MAP: Final[tuple[tuple[tuple[str, ...], AccountEventType], ...]] = (
    # Check specific multi-char operations before short substrings like "买"/"卖"
    (
        (
            "股息红利税",
            "红利税",
            "红利差异税",
            "红利差异扣税",
            "扣红利税",
            "红利税补缴",
        ),
        AccountEventType.TAX,
    ),
    (
        ("红股入账", "红股到账", "送股", "转增股", "股份转增", "送转股"),
        AccountEventType.SPLIT,
    ),
    (
        ("股息入账", "红利入账", "现金红利", "现金分红", "派息", "分红", "基金分红"),
        AccountEventType.DIVIDEND,
    ),
    (
        ("银证转入", "银行转证券", "资金转入", "转入资金", "三方存管转入"),
        AccountEventType.DEPOSIT,
    ),
    (
        ("银证转出", "证券转银行", "资金转出", "转出资金", "三方存管转出"),
        AccountEventType.WITHDRAWAL,
    ),
    (("利息归本", "银行利息", "结息", "现金利息"), AccountEventType.INTEREST),
    (
        ("手续费", "佣金补扣", "托管费", "过户费扣款", "费用扣收", "组合费"),
        AccountEventType.FEE,
    ),
    (
        (
            "证券买入",
            "担保品买入",
            "融资买入",
            "etf买入",
            "基金买入",
            "申购成交",
            "配股缴款",
            "买入",
        ),
        AccountEventType.BUY,
    ),
    (
        (
            "证券卖出",
            "担保品卖出",
            "融券卖出",
            "etf卖出",
            "基金卖出",
            "赎回成交",
            "卖出",
        ),
        AccountEventType.SELL,
    ),
)


@dataclass(frozen=True, kw_only=True)
class ParsedStatementEvent:
    """Normalized business event payload emitted by any StatementParser."""

    event_type: AccountEventType
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    source: AccountEventSource = AccountEventSource.FILE_IMPORT
    instrument_id: InstrumentId | None = None
    quantity: Decimal = _ZERO
    price: Decimal = _ZERO
    gross_amount: Decimal = _ZERO
    fees: Decimal = _ZERO
    tax: Decimal = _ZERO
    net_cash: Decimal | None = None
    flow_position: FlowPosition | None = None
    note: str = ""
    external_reference: str | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    executed_at: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedStatementItem:
    """One parsed (and optionally order-merged) statement entry with fingerprint."""

    row_numbers: tuple[int, ...]
    event: ParsedStatementEvent
    business_fingerprint: str
    merged_fill_count: int = 1
    raw_symbol: str | None = None
    raw_security_name: str | None = None
    raw_operation: str | None = None
    order_id: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StatementParseError:
    """One rejected statement row with 1-based line number and diagnostic reason."""

    row_number: int
    reason: str


@dataclass(frozen=True, slots=True)
class StatementParseResult:
    """Structured output of parsing a raw broker statement."""

    parser_name: StatementFormat
    detected_encoding: str
    delimiter: str
    total_rows: int
    items: tuple[ParsedStatementItem, ...]
    errors: tuple[StatementParseError, ...]
    warnings: tuple[str, ...]
    merged_order_groups: int = 0
    broker_template: BrokerTemplate = "ditto_csv"


class StatementParser(Protocol):
    """Pluggable broker statement parser contract."""

    @property
    def format_name(self) -> StatementFormat:
        """Canonical parser identifier."""
        ...

    def can_parse(self, headers: Sequence[str]) -> bool:
        """Return True when the normalized CSV/TSV headers match this broker format."""
        ...

    def parse(
        self,
        raw: bytes | str,
        *,
        actor: str,
        batch_key: str,
        account_id: str = "",
        symbol_resolver: SymbolResolver | None = None,
        merge_same_order: bool = True,
    ) -> StatementParseResult:
        """Parse raw statement bytes/text into idempotent business events + errors."""
        ...


def _stringify_excel_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return (
            value.date().isoformat()
            if (value.hour, value.minute, value.second) == (0, 0, 0)
            else value.strftime("%Y-%m-%d %H:%M:%S")
        )
    if isinstance(value, date | time):
        return (
            value.isoformat() if isinstance(value, date) else value.strftime("%H:%M:%S")
        )
    if isinstance(value, float):
        return (
            f"{value:.0f}"
            if value.is_integer()
            else f"{value:.8f}".rstrip("0").rstrip(".")
        )
    return str(value) if isinstance(value, bool | int) else str(value).strip()


def _rows_to_csv_text(rows: Sequence[Sequence[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in rows:
        if any(cell.strip() for cell in row):
            writer.writerow(row)
    return buf.getvalue()


def _decode_excel_bytes(
    raw: bytes,
    *,
    format_label: Literal["xlsx", "xls"],
) -> tuple[str, str]:
    invalid_prefix = (
        "invalid .xlsx workbook"
        if format_label == "xlsx"
        else "invalid binary .xls workbook"
    )
    try:
        wb = CalamineWorkbook.from_filelike(io.BytesIO(raw))
    except Exception as exc:
        raise StatementParseValidationError(f"{invalid_prefix}: {exc}") from exc
    try:
        for sheet_name in wb.sheet_names:
            try:
                sheet_rows = wb.get_sheet_by_name(sheet_name).to_python(
                    skip_empty_area=False
                )
            except Exception as exc:
                raise StatementParseValidationError(f"{invalid_prefix}: {exc}") from exc
            rows = [[_stringify_excel_cell(cell) for cell in row] for row in sheet_rows]
            csv_text = _rows_to_csv_text(rows)
            if csv_text.strip():
                return csv_text, format_label
    finally:
        wb.close()
    raise StatementParseValidationError(
        f"{format_label} workbook contains no non-empty rows"
    )


def decode_statement_bytes(raw: bytes | str) -> tuple[str, str]:
    """Decode binary .xlsx/.xls or UTF-8-SIG/UTF-8/GB18030/GBK statement bytes."""
    if isinstance(raw, str):
        if raw.startswith("\ufeff"):
            return raw.lstrip("\ufeff"), "utf-8-sig"
        return raw, "utf-8"
    if not raw:
        raise StatementParseValidationError("statement payload must be non-empty")
    if raw.startswith(_XLSX_MAGIC):
        return _decode_excel_bytes(raw, format_label="xlsx")
    if raw.startswith(_XLS_MAGIC):
        return _decode_excel_bytes(raw, format_label="xls")
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise StatementParseValidationError(
                "invalid utf-8-sig statement encoding"
            ) from exc
    for encoding in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise StatementParseValidationError(
        "unable to decode statement file as XLSX, XLS, UTF-8, GB18030, or GBK"
    )


def _clean_cell(raw: str | None) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip().strip("\u3000")
    if match := _EXCEL_FORMULA_RE.fullmatch(text):
        text = match.group(1).strip()
    if len(text) >= _MIN_QUOTED_LEN and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    return text


def _detect_delimiter_and_headers(text: str) -> tuple[str, list[str], int]:
    """Detect tab vs comma delimiter and locate the first valid header line."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise StatementParseValidationError("csv_text must be non-empty")
    for idx, line in enumerate(lines[:5]):
        tab_cnt = line.count("\t")
        comma_cnt = line.count(",")
        if tab_cnt >= _MIN_TAB_DELIM and tab_cnt >= comma_cnt:
            delim = "\t"
        elif comma_cnt >= 1:
            delim = ","
        else:
            continue
        parsed_header = next(csv.reader([line], delimiter=delim), [])
        cleaned = [_clean_cell(col) for col in parsed_header]
        if sum(1 for c in cleaned if c) >= _MIN_HEADER_COLS:
            return delim, cleaned, idx
    raise StatementParseValidationError("CSV header row is required")


def _instrument_id_int(value: InstrumentId) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise StatementParseValidationError(
            f"invalid instrument_id: {value!r}"
        ) from exc


def _normalize_executed_at(raw: str) -> str:
    cleaned = _clean_cell(raw)
    if dt_match := _DT_TIME_SUFFIX_RE.fullmatch(cleaned):
        cleaned = dt_match.group(1)
    if compact := _COMPACT_HMS_RE.fullmatch(cleaned):
        parts = (compact.group(1), compact.group(2), compact.group(3))
    elif hms := _HMS_RE.fullmatch(cleaned):
        parts = (hms.group(1), hms.group(2), hms.group(3) or "0")
    else:
        raise StatementParseValidationError(f"invalid executed_at time: {raw!r}")
    try:
        h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
        return time(h, m, s).strftime("%H:%M:%S")
    except ValueError as exc:
        raise StatementParseValidationError(
            f"invalid executed_at time: {raw!r}"
        ) from exc


def _normalize_trade_date(raw: str) -> str:
    cleaned = _clean_cell(raw)
    if not cleaned:
        raise StatementParseValidationError("missing trade_date")
    if " " in cleaned:
        cleaned = cleaned.split(" ", 1)[0]
    if "T" in cleaned:
        cleaned = cleaned.split("T", 1)[0]
    try:
        if compact := _COMPACT_DATE_RE.fullmatch(cleaned):
            y, m, d = (
                int(compact.group(1)),
                int(compact.group(2)),
                int(compact.group(3)),
            )
            return date(y, m, d).isoformat()
        if sep := _SEP_DATE_RE.fullmatch(cleaned):
            y, m, d = int(sep.group(1)), int(sep.group(2)), int(sep.group(3))
            return date(y, m, d).isoformat()
        return date.fromisoformat(cleaned).isoformat()
    except ValueError as exc:
        raise StatementParseValidationError(f"invalid trade_date: {raw!r}") from exc


def _parse_decimal(raw: str, *, field_name: str, allow_empty: bool = True) -> Decimal:
    cleaned = _clean_cell(raw).replace(",", "")
    if not cleaned or cleaned in {"--", "-", "N/A", "null"}:
        if allow_empty:
            return _ZERO
        raise StatementParseValidationError(f"missing {field_name}")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise StatementParseValidationError(f"invalid {field_name}: {raw!r}") from exc


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)


def _quantize_price(value: Decimal) -> Decimal:
    return value.quantize(_PRICE_Q, rounding=ROUND_HALF_UP)


_SAME_TIME_PRIORITY: Final[dict[AccountEventType, int]] = {
    AccountEventType.OPENING_CASH: 0,
    AccountEventType.DEPOSIT: 1,
    AccountEventType.DIVIDEND: 2,
    AccountEventType.INTEREST: 2,
    AccountEventType.SPLIT: 3,
    AccountEventType.TRANSFER_IN: 3,
    AccountEventType.BUY: 4,
    AccountEventType.SELL: 5,
    AccountEventType.TRANSFER_OUT: 6,
    AccountEventType.TAX: 7,
    AccountEventType.FEE: 8,
    AccountEventType.WITHDRAWAL: 9,
}


def _event_chronological_sort_key(
    ev: ParsedStatementEvent,
    *,
    order_id: str | None,
    first_row: int,
) -> tuple[object, ...]:
    return (
        ev.trade_date,
        ev.executed_at or "",
        _SAME_TIME_PRIORITY.get(ev.event_type, 50),
        ev.event_type.value,
        _instrument_id_int(ev.instrument_id) if ev.instrument_id is not None else -1,
        order_id or "",
        str(ev.quantity.normalize()),
        str(ev.price.normalize()),
        str(ev.gross_amount.normalize()),
        str(ev.fees.normalize()),
        str(ev.tax.normalize()),
        first_row,
    )


def compute_statement_row_fingerprint(
    event: ParsedStatementEvent,
    *,
    account_id: str,
    contract_no_or_row_ord: str,
) -> str:
    """Compute deterministic SHA-256 content fingerprint for one statement row."""
    payload = "|".join(
        (
            account_id,
            event.trade_date,
            (
                str(_instrument_id_int(event.instrument_id))
                if event.instrument_id is not None
                else ""
            ),
            event.event_type.value,
            str(event.quantity.normalize()),
            str(event.price.normalize()),
            str(event.gross_amount.normalize()),
            contract_no_or_row_ord,
        )
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def _business_fingerprint(
    *,
    parser_name: StatementFormat,
    event: ParsedStatementEvent,
    order_id: str | None,
    occurrence_index: int,
    account_id: str = "",
) -> str:
    _ = parser_name
    contract_or_ord = (
        f"{order_id}:{occurrence_index}"
        if order_id and occurrence_index > 0
        else (order_id or f"ord:{occurrence_index}")
    )
    return compute_statement_row_fingerprint(
        event,
        account_id=account_id,
        contract_no_or_row_ord=contract_or_ord,
    )


def _infer_cn_ts_code(raw_symbol: str) -> tuple[str, ...]:
    """Generate candidate canonical symbols (exact, inferred ts_code, 6-digit)."""
    cleaned = _clean_cell(raw_symbol).upper()
    if not cleaned:
        return ()
    candidates: list[str] = [cleaned]
    if pref := _PREFIXED_SYMBOL_RE.fullmatch(cleaned):
        ex, code = pref.group(1).upper(), pref.group(2)
        if ex in {"SH", "SZ", "BJ"}:
            candidates.append(f"{code}.{ex}")
        candidates.append(code)
    elif "." in cleaned:
        bare = cleaned.split(".", 1)[0]
        if _SIX_DIGIT_RE.fullmatch(bare):
            candidates.append(bare)
    elif _SIX_DIGIT_RE.fullmatch(cleaned):
        primary = _CN_EXCHANGE_SUFFIX_BY_LEAD.get(cleaned[0])
        if primary is not None:
            candidates.append(f"{cleaned}{primary}")
        candidates.extend(f"{cleaned}{s}" for s in (".SH", ".SZ", ".BJ"))
    return tuple(dict.fromkeys(candidates))


def build_reference_symbol_resolver(
    reference_store: ReferenceReaderPort,
) -> SymbolResolver:
    """Create a PIT-aware symbol resolver backed by ``instrument_master`` & aliases."""
    ticker_cache: dict[str, int] | None = None

    def _resolve(symbol: str, trade_date: date | None) -> int | None:
        nonlocal ticker_cache
        candidates = _infer_cn_ts_code(symbol)
        for cand in candidates:
            for source in ("tonghuashun", "tushare"):
                found = reference_store.resolve_instrument_id(
                    cand,
                    as_of_date=trade_date,
                    source=source,
                )
                if found is not None:
                    return found
        if ticker_cache is None:
            ticker_cache = {
                row.ticker.upper(): row.instrument_id
                for row in reference_store.list_instruments()
            }
        for cand in candidates:
            if cand in ticker_cache:
                return ticker_cache[cand]
        return None

    return _resolve


def _parse_business_event_type(raw_type: str) -> AccountEventType:
    try:
        resolved = AccountEventType(raw_type)
    except ValueError as exc:
        raise StatementParseValidationError(
            f"unknown account event type: {raw_type}"
        ) from exc
    if resolved in {AccountEventType.CORRECTION, AccountEventType.REVERSAL}:
        raise StatementParseValidationError("business event cannot be a control event")
    return resolved


def _parse_flow_position(value: str) -> FlowPosition:
    try:
        return FlowPosition(value)
    except ValueError as exc:
        raise StatementParseValidationError(f"unknown flow position: {value}") from exc


def _extract_executed_at(row: Mapping[str, str | None]) -> str | None:
    normalized_keys = {
        _clean_cell(key): val for key, val in row.items() if isinstance(key, str)
    }
    for col in _CSV_EXECUTED_AT_COLUMNS:
        raw = normalized_keys.get(col)
        cleaned = _clean_cell(raw)
        if cleaned:
            return _normalize_executed_at(cleaned)
    return None


class DittoStandardCsvParser:
    """Canonical Ditto CSV broker statement parser."""

    @property
    def format_name(self) -> StatementFormat:
        """Return canonical parser format identifier."""
        return "ditto_csv"

    def can_parse(self, headers: Sequence[str]) -> bool:
        """Match Ditto standard CSV headers with event_type and trade_date."""
        lowered = {_clean_cell(h).lower() for h in headers}
        return "event_type" in lowered and "trade_date" in lowered

    def parse(
        self,
        raw: bytes | str,
        *,
        actor: str,
        batch_key: str,
        account_id: str = "",
        symbol_resolver: SymbolResolver | None = None,
        merge_same_order: bool = True,
    ) -> StatementParseResult:
        """Parse Ditto standard CSV with deterministic content fingerprinting."""
        del symbol_resolver, merge_same_order
        text, encoding = decode_statement_bytes(raw)
        normalized = text.strip()
        if not normalized:
            raise StatementParseValidationError("csv_text must be non-empty")
        delim, _headers, header_idx = _detect_delimiter_and_headers(normalized)
        body_lines = [line for line in normalized.splitlines() if line.strip()][
            header_idx:
        ]
        reader = csv.DictReader(io.StringIO("\n".join(body_lines)), delimiter=delim)
        if not reader.fieldnames:
            raise StatementParseValidationError("CSV header row is required")

        items: list[ParsedStatementItem] = []
        raw_parsed: list[tuple[int, ParsedStatementEvent]] = []
        errors: list[StatementParseError] = []
        total_rows = 0

        for idx, row in enumerate(reader, start=header_idx + 2):
            if not any(_clean_cell(v) for v in row.values()):
                continue
            total_rows += 1
            try:
                ev = self._parse_row(
                    row=row,
                    row_index=idx,
                    actor=actor,
                    batch_key=batch_key,
                )
                raw_parsed.append((idx, ev))
            except (StatementParseValidationError, ValueError, InvalidOperation) as exc:
                errors.append(StatementParseError(row_number=idx, reason=str(exc)))

        raw_parsed.sort(
            key=lambda pair: _event_chronological_sort_key(
                pair[1],
                order_id=pair[1].external_reference,
                first_row=pair[0],
            )
        )
        items: list[ParsedStatementItem] = []
        seen_fp_counts: dict[str, int] = {}
        for idx, ev in raw_parsed:
            base_fp = _business_fingerprint(
                parser_name="ditto_csv",
                event=ev,
                order_id=ev.external_reference,
                occurrence_index=0,
                account_id=account_id,
            )
            occ = seen_fp_counts.get(base_fp, 0)
            seen_fp_counts[base_fp] = occ + 1
            fp = _business_fingerprint(
                parser_name="ditto_csv",
                event=ev,
                order_id=ev.external_reference,
                occurrence_index=occ,
                account_id=account_id,
            )
            final_ev = (
                ev if ev.idempotency_key else replace(ev, idempotency_key=f"stmt:{fp}")
            )
            items.append(
                ParsedStatementItem(
                    row_numbers=(idx,),
                    event=final_ev,
                    business_fingerprint=fp,
                    merged_fill_count=1,
                    raw_operation=final_ev.event_type.value,
                    order_id=final_ev.external_reference,
                )
            )

        return StatementParseResult(
            parser_name="ditto_csv",
            detected_encoding=encoding,
            delimiter=delim,
            total_rows=total_rows,
            items=tuple(items),
            errors=tuple(errors),
            warnings=(),
            merged_order_groups=0,
        )

    @staticmethod
    def _parse_row(
        *,
        row: Mapping[str, str | None],
        row_index: int,
        actor: str,
        batch_key: str,
    ) -> ParsedStatementEvent:
        def _cell(key: str, default: str = "") -> str:
            val = row.get(key)
            return val.strip() if isinstance(val, str) else default

        raw_type = _cell("event_type").lower()
        if not raw_type:
            raise StatementParseValidationError("missing event_type")
        event_type = _parse_business_event_type(raw_type)
        trade_date = _cell("trade_date")
        settlement_date = _cell("settlement_date") or trade_date
        raw_iid = _cell("instrument_id")
        if raw_iid:
            try:
                instrument_id: InstrumentId | None = InstrumentId(int(raw_iid))
            except ValueError as exc:
                raise StatementParseValidationError(
                    f"invalid instrument_id: {raw_iid!r}"
                ) from exc
        else:
            instrument_id = None
        raw_tags = _cell("tags")
        tags = (
            tuple(t.strip() for t in raw_tags.replace(";", ",").split(",") if t.strip())
            if raw_tags
            else ()
        )
        raw_flow = _cell("flow_position")
        flow_pos = _parse_flow_position(raw_flow) if raw_flow else None
        row_idem = _cell("idempotency_key")
        executed_at = _extract_executed_at(row)
        return ParsedStatementEvent(
            event_type=event_type,
            trade_date=trade_date,
            settlement_date=settlement_date,
            idempotency_key=row_idem,
            actor=actor,
            source=AccountEventSource.FILE_IMPORT,
            instrument_id=instrument_id,
            quantity=Decimal(_cell("quantity") or "0"),
            price=Decimal(_cell("price") or "0"),
            gross_amount=Decimal(_cell("gross_amount") or "0"),
            fees=Decimal(_cell("fees") or "0"),
            tax=Decimal(_cell("tax") or "0"),
            flow_position=flow_pos,
            note=_cell("note"),
            external_reference=_cell("external_reference") or None,
            planned_entry=(
                Decimal(_cell("planned_entry")) if _cell("planned_entry") else None
            ),
            planned_stop=(
                Decimal(_cell("planned_stop")) if _cell("planned_stop") else None
            ),
            planned_target=(
                Decimal(_cell("planned_target")) if _cell("planned_target") else None
            ),
            risk_1r=Decimal(_cell("risk_1r")) if _cell("risk_1r") else None,
            tags=tags,
            signal_id=_cell("signal_id") or None,
            executed_at=executed_at,
        )


@dataclass(frozen=True, slots=True)
class _RawThsRow:
    row_number: int
    event_type: AccountEventType
    trade_date: str
    executed_at: str | None
    instrument_id: InstrumentId | None
    raw_symbol: str | None
    raw_name: str | None
    raw_operation: str
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    flow_position: FlowPosition | None
    order_id: str | None
    note: str
    tags: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _detect_cn_broker_template(headers: Sequence[str]) -> BrokerTemplate:
    cleaned = {_clean_cell(h) for h in headers}
    if "交割日期" in cleaned or "业务标志" in cleaned or "资金本次余额" in cleaned:
        return "huatai"
    if "业务类型" in cleaned or "成交股数" in cleaned or "清算金额" in cleaned:
        return "citic"
    if "业务摘要" in cleaned or "合同号" in cleaned:
        return "cms"
    if "资金余额" in cleaned and "发生日期" in cleaned and "发生金额" in cleaned:
        return "eastmoney"
    return "tonghuashun"


def _is_repo_symbol(raw_symbol: str | None) -> bool:
    if not raw_symbol:
        return False
    bare = _clean_cell(raw_symbol).split(".", 1)[0]
    return bare.startswith(_REPO_SYMBOL_PREFIXES)


_SPECIAL_CN_OP_RULES: Final[
    tuple[tuple[tuple[str, ...], AccountEventType, tuple[str, ...]], ...]
] = (
    (_CB_BUY_KEYWORDS, AccountEventType.BUY, ("可转债",)),
    (_CB_SELL_KEYWORDS, AccountEventType.SELL, ("可转债",)),
    (_IPO_BUY_KEYWORDS, AccountEventType.BUY, ("新股中签",)),
)


_GC001_TRADE_AMT_COLS: Final[tuple[str, ...]] = (
    "成交金额",
    "成交额",
    "成交总金额",
    "本金",
    "发生本金",
)
_GC001_PRINCIPAL_FLOOR_CNY: Final[Decimal] = Decimal("10000")


def _is_cb_symbol(raw_symbol: str | None) -> bool:
    if not raw_symbol:
        return False
    digits = _clean_cell(raw_symbol).split(".", 1)[0]
    if _is_repo_symbol(raw_symbol):
        return False
    return digits.startswith(("11", "12", "13"))


def _match_special_cn_operation(
    cleaned: str,
    lowered: str,
    raw_symbol: str | None,
    signed_qty: Decimal | None = None,
) -> tuple[bool, AccountEventType | None, tuple[str, ...], str | None]:
    if any(kw in lowered for kw in _GC001_MATURE_KEYWORDS) or (
        _is_repo_symbol(raw_symbol)
        and any(k in lowered for k in ("购回", "到期", "利息"))
    ):
        return True, AccountEventType.INTEREST, ("GC001逆回购",), None
    if any(kw in lowered for kw in _SKIP_INFO_OP_KEYWORDS) or (
        _is_repo_symbol(raw_symbol)
        and any(k in lowered for k in ("拆出", "卖出", "回购"))
    ):
        return (
            True,
            None,
            (),
            f"已跳过非成交/本金拆出行 ({cleaned}), 避免重复计入外部现金流",
        )
    if any(kw in lowered for kw in _CB_CONVERT_KEYWORDS):
        # Map outgoing convertible bond leg -> TRANSFER_OUT (reduces bond holding)
        # and incoming converted stock leg -> TRANSFER_IN (creates/increases equity)
        # so AccountLedgerRebuilder preserves exact share conservation without
        # doubling bonds or crashing on newly converted equity positions.
        is_outgoing = (signed_qty is not None and signed_qty < _ZERO) or (
            _is_cb_symbol(raw_symbol)
            and (signed_qty is None or signed_qty <= _ZERO or "入" not in lowered)
        )
        ev = (
            AccountEventType.TRANSFER_OUT
            if is_outgoing
            else AccountEventType.TRANSFER_IN
        )
        return (
            True,
            ev,
            ("可转债转股",),
            (
                f"可转债转股 ({cleaned}) 已按方向映射为 {ev.value}, "
                "请核对转股后股数与成本基数"
            ),
        )
    for keywords, ev_type, tags in _SPECIAL_CN_OP_RULES:
        if any(kw in lowered for kw in keywords):
            return True, ev_type, tags, None
    return False, None, (), None


def _classify_cn_operation(
    raw_op: str,
    *,
    raw_symbol: str | None = None,
    signed_qty: Decimal | None = None,
) -> tuple[AccountEventType | None, tuple[str, ...], str | None]:
    """Classify Chinese broker operations including GC001, CBs, and IPOs."""
    cleaned = _clean_cell(raw_op)
    lowered = cleaned.lower()
    if not cleaned:
        raise StatementParseValidationError("missing 业务名称/买卖标志/操作")
    matched, special_type, special_tags, special_warn = _match_special_cn_operation(
        cleaned, lowered, raw_symbol, signed_qty=signed_qty
    )
    if matched:
        return special_type, special_tags, special_warn
    for keywords, ev_type in _THS_OP_MAP:
        if any(kw in lowered for kw in keywords):
            return ev_type, (), None
    short_side = {
        "买": AccountEventType.BUY,
        "B": AccountEventType.BUY,
        "b": AccountEventType.BUY,
        "卖": AccountEventType.SELL,
        "S": AccountEventType.SELL,
        "s": AccountEventType.SELL,
    }.get(cleaned)
    if short_side is not None:
        return short_side, (), None
    raise StatementParseValidationError(
        f"unsupported broker statement operation: {cleaned!r}"
    )


def _first_col(row: Mapping[str, str], aliases: Sequence[str]) -> str:
    for col in aliases:
        val = row.get(col)
        if val:
            return val
    return ""


def _first_nonzero_decimal_col(
    row: Mapping[str, str],
    aliases: Sequence[str],
    *,
    field_name: str,
) -> Decimal:
    """Return the first positive magnitude across aliases, skipping explicit zeros."""
    for col in aliases:
        raw = row.get(col)
        if not raw:
            continue
        parsed = abs(_parse_decimal(raw, field_name=field_name))
        if parsed > _ZERO:
            return parsed
    return _ZERO


def _sum_fee_cols(row: Mapping[str, str], aliases: Sequence[str]) -> Decimal:
    total = _ZERO
    for col in aliases:
        raw = row.get(col, "")
        if raw:
            total += abs(_parse_decimal(raw, field_name=col))
    return total


def _classify_ths_operation(raw_op: str) -> AccountEventType:
    cleaned = _clean_cell(raw_op)
    lowered = cleaned.lower()
    if not cleaned:
        raise StatementParseValidationError("missing 业务名称/买卖标志/操作")
    for keywords, ev_type in _THS_OP_MAP:
        if any(kw in lowered for kw in keywords):
            return ev_type
    if cleaned in {"买", "B", "b"}:
        return AccountEventType.BUY
    if cleaned in {"卖", "S", "s"}:
        return AccountEventType.SELL
    raise StatementParseValidationError(
        f"unsupported Tonghuashun operation: {cleaned!r}"
    )


class TonghuashunStatementParser:
    """Tonghuashun (同花顺) Chinese CSV/TSV broker statement parser (Stage N4D)."""

    @property
    def format_name(self) -> StatementFormat:
        """Return canonical parser format identifier."""
        return "tonghuashun"

    def can_parse(self, headers: Sequence[str]) -> bool:
        """Match Chinese Tonghuashun headers with >=2 signature columns."""
        cleaned = {_clean_cell(h) for h in headers}
        has_date = bool(cleaned & set(_THS_DATE_COLS))
        has_op = bool(cleaned & set(_THS_OP_COLS))
        sig_count = len(cleaned & _THS_SIGNATURE_HEADERS)
        return (has_date and has_op) or sig_count >= _MIN_THS_SIG_COLS

    def parse(
        self,
        raw: bytes | str,
        *,
        actor: str,
        batch_key: str,
        account_id: str = "",
        symbol_resolver: SymbolResolver | None = None,
        merge_same_order: bool = True,
        broker_template_override: BrokerTemplate | None = None,
    ) -> StatementParseResult:
        """Parse Chinese broker XLSX/XLS/CSV/TSV statements across 5 templates."""
        del (
            batch_key
        )  # Chinese broker fingerprints are strictly business-field deterministic
        text, encoding = decode_statement_bytes(raw)
        normalized = text.strip()
        if not normalized:
            raise StatementParseValidationError("statement payload must be non-empty")
        delim, headers, header_idx = _detect_delimiter_and_headers(normalized)
        detected_template = broker_template_override or _detect_cn_broker_template(
            headers
        )
        body_lines = [line for line in normalized.splitlines() if line.strip()][
            header_idx:
        ]
        reader = csv.reader(io.StringIO("\n".join(body_lines)), delimiter=delim)
        _ = next(reader, None)  # skip header

        parsed_rows: list[_RawThsRow] = []
        errors: list[StatementParseError] = []
        warnings: list[str] = []
        total_rows = 0

        for idx, raw_cols in enumerate(reader, start=header_idx + 2):
            row_map = {
                headers[i]: _clean_cell(raw_cols[i])
                for i in range(min(len(headers), len(raw_cols)))
                if headers[i]
            }
            if not any(row_map.values()):
                continue
            total_rows += 1
            try:
                parsed_row, skip_warning = self._parse_ths_row(
                    row_map=row_map,
                    row_number=idx,
                    symbol_resolver=symbol_resolver,
                )
                if skip_warning is not None:
                    warnings.append(f"第 {idx} 行: {skip_warning}")
                if parsed_row is not None:
                    parsed_rows.append(parsed_row)
            except (StatementParseValidationError, ValueError, InvalidOperation) as exc:
                errors.append(StatementParseError(row_number=idx, reason=str(exc)))

        items, merged_groups, merge_warnings = self._assemble_items(
            parsed_rows=parsed_rows,
            actor=actor,
            account_id=account_id,
            merge_same_order=merge_same_order,
        )
        warnings.extend(merge_warnings)
        return StatementParseResult(
            parser_name="tonghuashun",
            detected_encoding=encoding,
            delimiter=delim,
            total_rows=total_rows,
            items=tuple(items),
            errors=tuple(errors),
            warnings=tuple(warnings),
            merged_order_groups=merged_groups,
            broker_template=detected_template,
        )

    @staticmethod
    def _resolve_ths_instrument(
        *,
        ev_type: AccountEventType,
        raw_symbol: str | None,
        trade_day: date,
        symbol_resolver: SymbolResolver | None,
    ) -> InstrumentId | None:
        requires_instrument = ev_type in {
            AccountEventType.BUY,
            AccountEventType.SELL,
            AccountEventType.DIVIDEND,
            AccountEventType.SPLIT,
        }
        if not raw_symbol:
            if requires_instrument:
                raise StatementParseValidationError(
                    f"{ev_type.value} requires 证券代码"
                )
            return None
        if symbol_resolver is None:
            if requires_instrument:
                raise StatementParseValidationError(
                    f"symbol_resolver required to map security code {raw_symbol!r}"
                )
            return None
        resolved = symbol_resolver(raw_symbol, trade_day)
        if resolved is not None:
            return InstrumentId(resolved)
        if requires_instrument:
            raise StatementParseValidationError(
                f"unresolved Tonghuashun security code: {raw_symbol!r}"
            )
        return None

    @staticmethod
    def _normalize_ths_trade_amounts(
        *,
        ev_type: AccountEventType,
        qty: Decimal,
        price: Decimal,
        gross: Decimal,
        fees: Decimal,
        tax: Decimal,
        allow_zero_price: bool = False,
    ) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, FlowPosition | None]:
        if qty <= _ZERO:
            raise StatementParseValidationError(
                f"{ev_type.value} quantity must be positive"
            )
        if price <= _ZERO and gross > _ZERO:
            price = _quantize_price(gross / qty)
        if price <= _ZERO and not allow_zero_price:
            raise StatementParseValidationError(
                f"{ev_type.value} price must be positive"
            )
        if gross <= _ZERO and price > _ZERO:
            gross = _quantize_money(qty * price)
        return qty, price, gross, fees, tax, None

    @classmethod
    def _normalize_ths_amounts(
        cls,
        *,
        ev_type: AccountEventType,
        qty: Decimal,
        price: Decimal,
        gross: Decimal,
        fees: Decimal,
        tax: Decimal,
        allow_zero_transfer_price: bool = False,
    ) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, FlowPosition | None]:
        if ev_type in {
            AccountEventType.BUY,
            AccountEventType.SELL,
            AccountEventType.TRANSFER_IN,
            AccountEventType.TRANSFER_OUT,
        }:
            return cls._normalize_ths_trade_amounts(
                ev_type=ev_type,
                qty=qty,
                price=price,
                gross=gross,
                fees=fees,
                tax=tax,
                allow_zero_price=(
                    allow_zero_transfer_price
                    and ev_type
                    in {AccountEventType.TRANSFER_IN, AccountEventType.TRANSFER_OUT}
                ),
            )

        if ev_type is AccountEventType.SPLIT:
            if qty <= _ZERO:
                raise StatementParseValidationError(
                    "红股入账/送股 quantity must be positive"
                )
            return qty, _ZERO, _ZERO, _ZERO, _ZERO, None

        if ev_type in {AccountEventType.TAX, AccountEventType.FEE}:
            fallback = tax if ev_type is AccountEventType.TAX else fees
            resolved_gross = gross if gross > _ZERO else fallback
            if resolved_gross <= _ZERO:
                label = "红利税/税费" if ev_type is AccountEventType.TAX else "费用扣收"
                raise StatementParseValidationError(
                    f"{label} gross_amount must be positive"
                )
            return _ZERO, _ZERO, resolved_gross, _ZERO, _ZERO, None

        if ev_type is AccountEventType.OTHER_CORPORATE_ACTION:
            return qty, price, gross, fees, tax, None

        if gross <= _ZERO:
            label = {
                AccountEventType.DEPOSIT: "银证转入",
                AccountEventType.WITHDRAWAL: "银证转出",
            }.get(ev_type, ev_type.value)
            raise StatementParseValidationError(
                f"{label} gross_amount must be positive"
            )
        flow_pos = {
            AccountEventType.DEPOSIT: FlowPosition.START_OF_DAY,
            AccountEventType.WITHDRAWAL: FlowPosition.END_OF_DAY,
        }.get(ev_type)
        return _ZERO, _ZERO, gross, fees, tax, flow_pos

    @classmethod
    def _parse_ths_row(
        cls,
        *,
        row_map: Mapping[str, str],
        row_number: int,
        symbol_resolver: SymbolResolver | None,
    ) -> tuple[_RawThsRow | None, str | None]:
        trade_date_s = _normalize_trade_date(_first_col(row_map, _THS_DATE_COLS))
        trade_day = date.fromisoformat(trade_date_s)
        raw_time = _first_col(row_map, _THS_TIME_COLS)
        executed_at = _normalize_executed_at(raw_time) if raw_time else None

        raw_symbol = _first_col(row_map, _THS_SYMBOL_COLS) or None
        raw_name = _first_col(row_map, _THS_NAME_COLS) or None
        raw_op = _first_col(row_map, _THS_OP_COLS)
        signed_qty = _parse_decimal(
            _first_col(row_map, _THS_QTY_COLS), field_name="quantity"
        )
        ev_type, extra_tags, op_warning = _classify_cn_operation(
            raw_op, raw_symbol=raw_symbol, signed_qty=signed_qty
        )
        if ev_type is None:
            return None, op_warning

        order_id = _first_col(row_map, _THS_ORDER_COLS) or None
        note = _first_col(row_map, _THS_NOTE_COLS)

        instrument_id = cls._resolve_ths_instrument(
            ev_type=ev_type,
            raw_symbol=raw_symbol,
            trade_day=trade_day,
            symbol_resolver=symbol_resolver,
        )
        raw_qty = abs(signed_qty)
        raw_price = abs(
            _parse_decimal(_first_col(row_map, _THS_PRICE_COLS), field_name="price")
        )
        if ev_type in {
            AccountEventType.BUY,
            AccountEventType.SELL,
            AccountEventType.TRANSFER_IN,
            AccountEventType.TRANSFER_OUT,
        }:
            raw_gross = abs(
                _parse_decimal(
                    _first_col(row_map, _THS_GROSS_COLS), field_name="gross_amount"
                )
            )
        elif "GC001逆回购" in extra_tags:
            trade_amt = _first_nonzero_decimal_col(
                row_map, _GC001_TRADE_AMT_COLS, field_name="成交金额"
            )
            settle_amt = _first_nonzero_decimal_col(
                row_map,
                ("发生金额", "清算金额", "金额"),
                field_name="gross_amount",
            )
            if settle_amt > trade_amt > _ZERO:
                raw_gross = settle_amt - trade_amt
            elif trade_amt > _ZERO and settle_amt <= trade_amt:
                return (
                    None,
                    (
                        f"已跳过逆回购本金归还行 (成交本金={trade_amt}, "
                        f"发生金额={settle_amt}), 净利息为 0"
                    ),
                )
            elif trade_amt <= _ZERO and settle_amt >= _GC001_PRINCIPAL_FLOOR_CNY:
                return (
                    None,
                    (
                        f"逆回购到期行缺少成交本金金额 (发生金额={settle_amt}), "
                        "已跳过以避免将本金误记为利息"
                    ),
                )
            else:
                raw_gross = settle_amt
        else:
            # Non-trade cash/dividend/tax/fee rows often put "0.00" in 成交金额
            # and the actual amount in 发生金额 / 清算金额.
            raw_gross = _first_nonzero_decimal_col(
                row_map, _THS_GROSS_COLS, field_name="gross_amount"
            )
        comm = _sum_fee_cols(row_map, _THS_COMM_COLS)
        other_fees = _sum_fee_cols(row_map, _THS_OTHER_FEE_COLS)
        stamp = _sum_fee_cols(row_map, _THS_STAMP_COLS)

        qty, price, gross, fees, tax, flow_pos = cls._normalize_ths_amounts(
            ev_type=ev_type,
            qty=raw_qty,
            price=raw_price,
            gross=raw_gross,
            fees=_quantize_money(comm + other_fees),
            tax=_quantize_money(stamp),
            allow_zero_transfer_price=CB_CONVERSION_TAG in extra_tags,
        )
        note_parts = [part for part in (raw_op, raw_name, note) if part]
        row_warnings = (op_warning,) if op_warning is not None else ()
        return (
            _RawThsRow(
                row_number=row_number,
                event_type=ev_type,
                trade_date=trade_date_s,
                executed_at=executed_at,
                instrument_id=instrument_id,
                raw_symbol=raw_symbol,
                raw_name=raw_name,
                raw_operation=raw_op,
                quantity=qty,
                price=_quantize_price(price) if price > _ZERO else _ZERO,
                gross_amount=_quantize_money(gross) if gross > _ZERO else _ZERO,
                fees=fees,
                tax=tax,
                flow_position=flow_pos,
                order_id=order_id,
                note=" | ".join(dict.fromkeys(note_parts)),
                tags=extra_tags,
                warnings=row_warnings,
            ),
            None,
        )

    @staticmethod
    def _merge_ths_legs(
        legs: Sequence[_RawThsRow],
        *,
        actor: str,
    ) -> tuple[ParsedStatementEvent, tuple[int, ...], str | None]:
        first = legs[0]
        if len(legs) <= 1:
            return _row_to_event(first, actor=actor), (first.row_number,), None
        total_qty = sum((x.quantity for x in legs), _ZERO)
        total_qp = sum((x.quantity * x.price for x in legs), _ZERO)
        total_gross = _quantize_money(sum((x.gross_amount for x in legs), _ZERO))
        vwap = (
            _quantize_price(total_gross / total_qty)
            if total_gross > _ZERO
            else _quantize_price(total_qp / total_qty)
        )
        total_fees = _quantize_money(sum((x.fees for x in legs), _ZERO))
        total_tax = _quantize_money(sum((x.tax for x in legs), _ZERO))
        times = [x.executed_at for x in legs if x.executed_at is not None]
        earliest_time = min(times) if times else None
        row_nums = tuple(x.row_number for x in legs)
        note = f"{first.note} [合并{len(legs)}笔同委托成交, 合同号:{first.order_id}]"
        warn_msg = (
            f"合同编号 {first.order_id} ({first.raw_symbol}) "
            f"合并 {len(legs)} 笔分拆成交, 总量 {total_qty}, 均价 {vwap}"
        )
        ev = ParsedStatementEvent(
            event_type=first.event_type,
            trade_date=first.trade_date,
            settlement_date=first.trade_date,
            idempotency_key="",
            actor=actor,
            source=AccountEventSource.FILE_IMPORT,
            instrument_id=first.instrument_id,
            quantity=total_qty,
            price=vwap,
            gross_amount=total_gross,
            fees=total_fees,
            tax=total_tax,
            flow_position=first.flow_position,
            note=note,
            external_reference=first.order_id,
            tags=tuple(dict.fromkeys(tag for leg in legs for tag in leg.tags)),
            executed_at=earliest_time,
        )
        return ev, row_nums, warn_msg

    @classmethod
    def _assemble_items(
        cls,
        *,
        parsed_rows: Sequence[_RawThsRow],
        actor: str,
        account_id: str = "",
        merge_same_order: bool,
    ) -> tuple[list[ParsedStatementItem], int, list[str]]:
        type _MergeKey = tuple[str, str, int, AccountEventType]
        grouped: dict[_MergeKey, list[_RawThsRow]] = {}
        ordered_slots: list[_MergeKey | _RawThsRow] = []

        for r in parsed_rows:
            can_merge = (
                merge_same_order
                and r.order_id is not None
                and r.instrument_id is not None
                and r.event_type in {AccountEventType.BUY, AccountEventType.SELL}
            )
            if can_merge and r.order_id is not None and r.instrument_id is not None:
                key: _MergeKey = (
                    r.trade_date,
                    r.order_id,
                    _instrument_id_int(r.instrument_id),
                    r.event_type,
                )
                if key not in grouped:
                    grouped[key] = []
                    ordered_slots.append(key)
                grouped[key].append(r)
            else:
                ordered_slots.append(r)

        assembled: list[
            tuple[
                ParsedStatementEvent,
                tuple[int, ...],
                int,
                tuple[str, ...],
                _RawThsRow,
            ]
        ] = []
        warnings: list[str] = []
        merged_groups = 0

        for slot in ordered_slots:
            if isinstance(slot, tuple):
                legs = sorted(
                    grouped[slot],
                    key=lambda leg: (leg.executed_at or "", leg.row_number),
                )
                draft_ev, row_nums, warn_msg = cls._merge_ths_legs(legs, actor=actor)
                item_warnings = (warn_msg,) if warn_msg is not None else ()
                if warn_msg is not None:
                    merged_groups += 1
                    warnings.append(warn_msg)
                fill_count = len(legs)
                meta_row = legs[0]
            else:
                row_nums = (slot.row_number,)
                draft_ev = _row_to_event(slot, actor=actor)
                fill_count = 1
                item_warnings = slot.warnings
                warnings.extend(slot.warnings)
                meta_row = slot
            assembled.append((draft_ev, row_nums, fill_count, item_warnings, meta_row))

        # Sort chronologically BEFORE computing occurrence_index so re-imports
        # in reverse or arbitrary file order keep identical fingerprints & keys.
        assembled.sort(
            key=lambda entry: _event_chronological_sort_key(
                entry[0],
                order_id=entry[4].order_id,
                first_row=entry[1][0],
            )
        )

        items: list[ParsedStatementItem] = []
        seen_fp_counts: dict[str, int] = {}
        for draft_ev, row_nums, fill_count, item_warnings, meta_row in assembled:
            base_fp = _business_fingerprint(
                parser_name="tonghuashun",
                event=draft_ev,
                order_id=meta_row.order_id,
                occurrence_index=0,
                account_id=account_id,
            )
            occ = seen_fp_counts.get(base_fp, 0)
            seen_fp_counts[base_fp] = occ + 1
            fp = _business_fingerprint(
                parser_name="tonghuashun",
                event=draft_ev,
                order_id=meta_row.order_id,
                occurrence_index=occ,
                account_id=account_id,
            )
            final_ev = replace(
                draft_ev,
                idempotency_key=f"stmt:{fp}",
            )
            items.append(
                ParsedStatementItem(
                    row_numbers=row_nums,
                    event=final_ev,
                    business_fingerprint=fp,
                    merged_fill_count=fill_count,
                    raw_symbol=meta_row.raw_symbol,
                    raw_security_name=meta_row.raw_name,
                    raw_operation=meta_row.raw_operation,
                    order_id=meta_row.order_id,
                    warnings=item_warnings,
                )
            )

        return items, merged_groups, warnings


def _row_to_event(row: _RawThsRow, *, actor: str) -> ParsedStatementEvent:
    return ParsedStatementEvent(
        event_type=row.event_type,
        trade_date=row.trade_date,
        settlement_date=row.trade_date,
        idempotency_key="",
        actor=actor,
        source=AccountEventSource.FILE_IMPORT,
        instrument_id=row.instrument_id,
        quantity=row.quantity,
        price=row.price,
        gross_amount=row.gross_amount,
        fees=row.fees,
        tax=row.tax,
        flow_position=row.flow_position,
        note=row.note,
        external_reference=row.order_id,
        tags=row.tags,
        executed_at=row.executed_at,
    )


_DEFAULT_PARSERS: Final[tuple[StatementParser, ...]] = (
    DittoStandardCsvParser(),
    TonghuashunStatementParser(),
)


def _as_cn_broker_template(value: StatementParserFormat) -> BrokerTemplate | None:
    if value in {"tonghuashun", "eastmoney", "huatai", "citic", "cms"}:
        return value
    return None


def _select_statement_parser(
    text: str,
    *,
    parser_format: StatementParserFormat,
    parsers: Sequence[StatementParser],
) -> tuple[StatementParser, BrokerTemplate | None]:
    broker_override = _as_cn_broker_template(parser_format)
    if parser_format == "ditto_csv":
        selected: StatementParser | None = next(
            (p for p in parsers if p.format_name == "ditto_csv"), None
        )
    elif broker_override is not None:
        selected = next((p for p in parsers if p.format_name == "tonghuashun"), None)
    else:
        _delim, headers, _idx = _detect_delimiter_and_headers(text)
        selected = next((p for p in parsers if p.can_parse(headers)), None)
        if selected is None:
            raise StatementParseValidationError(
                "unable to auto-detect statement format from headers; supported "
                "formats: ditto_csv, tonghuashun, eastmoney, huatai, citic, cms"
            )
    if selected is None:
        raise StatementParseValidationError(
            f"unsupported statement parser_format: {parser_format}"
        )
    return selected, broker_override


@dataclass(frozen=True, slots=True)
class _StatementDispatchConfig:
    parser_format: StatementParserFormat
    actor: str
    batch_key: str
    account_id: str
    symbol_resolver: SymbolResolver | None
    merge_same_order: bool
    parsers: Sequence[StatementParser]


def _dispatch_statement_parse(
    raw: bytes | str,
    cfg: _StatementDispatchConfig,
) -> StatementParseResult:
    text, _encoding = decode_statement_bytes(raw)
    selected, broker_override = _select_statement_parser(
        text, parser_format=cfg.parser_format, parsers=cfg.parsers
    )
    if isinstance(selected, TonghuashunStatementParser):
        return selected.parse(
            raw,
            actor=cfg.actor,
            batch_key=cfg.batch_key,
            account_id=cfg.account_id,
            symbol_resolver=cfg.symbol_resolver,
            merge_same_order=cfg.merge_same_order,
            broker_template_override=broker_override,
        )
    return selected.parse(
        raw,
        actor=cfg.actor,
        batch_key=cfg.batch_key,
        account_id=cfg.account_id,
        symbol_resolver=cfg.symbol_resolver,
        merge_same_order=cfg.merge_same_order,
    )


def parse_account_statement(
    raw: bytes | str,
    *,
    account_id: str,
    actor: str,
    batch_key: str,
    parser_format: StatementParserFormat = "auto",
    symbol_resolver: SymbolResolver | None = None,
    merge_same_order: bool = True,
) -> StatementParseResult:
    """Parse raw broker statement scoped to ``account_id`` for row fingerprinting."""
    return _dispatch_statement_parse(
        raw,
        _StatementDispatchConfig(
            parser_format=parser_format,
            actor=actor,
            batch_key=batch_key,
            account_id=account_id,
            symbol_resolver=symbol_resolver,
            merge_same_order=merge_same_order,
            parsers=_DEFAULT_PARSERS,
        ),
    )


def parse_statement(
    raw: bytes | str,
    *,
    parser_format: StatementParserFormat = "auto",
    actor: str,
    batch_key: str,
    symbol_resolver: SymbolResolver | None = None,
    merge_same_order: bool = True,
    parsers: Sequence[StatementParser] = _DEFAULT_PARSERS,
) -> StatementParseResult:
    """Detect or select a StatementParser and parse raw broker statement data."""
    return _dispatch_statement_parse(
        raw,
        _StatementDispatchConfig(
            parser_format=parser_format,
            actor=actor,
            batch_key=batch_key,
            account_id="",
            symbol_resolver=symbol_resolver,
            merge_same_order=merge_same_order,
            parsers=parsers,
        ),
    )
