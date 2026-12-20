"""Stage A3A tests: Excel (.xlsx/.xls), 5 CN brokers, GC001/CB/IPO & reconciliation."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

import openpyxl
import pytest
import xlrd
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.commands.account_reconciliation import (
    BrokerPositionSnapshotInput,
    ReconciliationLookups,
    parse_broker_snapshot_text,
    reconcile_account_snapshot,
)
from ditto_application.exceptions import AppCommandError
from ditto_execution.statements.parsers import (
    _XLS_MAGIC,
    _XLSX_MAGIC,
    StatementParseValidationError,
    _classify_cn_operation,
    _detect_cn_broker_template,
    _stringify_excel_cell,
    decode_statement_bytes,
    parse_statement,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    CashSnapshot,
    PortfolioPositionSnapshot,
    PortfolioSnapshot,
)


def _resolver(symbol: str, trade_date: date | None) -> int | None:
    del trade_date
    mapping = {
        "600519": 101,
        "600519.SH": 101,
        "000001": 102,
        "000001.SZ": 102,
        "113050": 301,
        "113050.SH": 301,
        "688981": 401,
        "688981.SH": 401,
        "510300": 201,
        "510300.SH": 201,
    }
    return mapping.get(symbol.upper())


def _label_lookup(iid: int) -> tuple[str, str] | None:
    labels = {
        101: ("600519.SH", "贵州茅台"),
        102: ("000001.SZ", "平安银行"),
        201: ("510300.SH", "沪深300ETF"),
    }
    return labels.get(iid)


def _build_xlsx_bytes(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_decode_real_binary_xlsx_and_excel_cell_types() -> None:
    """Decode real openpyxl .xlsx workbooks with dates, floats, bools & ints."""
    raw = _build_xlsx_bytes(
        [
            [
                "交割日期",
                "成交时间",
                "证券代码",
                "证券名称",
                "业务标志",
                "成交数量",
                "成交均价",
                "成交金额",
                "净佣金",
                "印花税",
                "过户费",
                "合同编号",
            ],
            [
                datetime(2026, 6, 3, 0, 0, 0),
                "09:35:00",
                "600519",
                "贵州茅台",
                "证券买入",
                100.0,
                1720.5,
                172050.0,
                17.2,
                0.0,
                1.72,
                "HT-XLSX-1",
            ],
        ]
    )
    assert raw.startswith(_XLSX_MAGIC)
    csv_text, enc = decode_statement_bytes(raw)
    assert enc == "xlsx"
    assert "2026-06-03" in csv_text
    assert "1720.5" in csv_text

    res = parse_statement(
        raw,
        parser_format="auto",
        actor="excel-user",
        batch_key="xlsx-1",
        symbol_resolver=_resolver,
    )
    assert res.detected_encoding == "xlsx"
    assert res.broker_template == "huatai"
    assert res.errors == ()
    assert len(res.items) == 1
    ev = res.items[0].event
    assert ev.event_type is AccountEventType.BUY
    assert ev.instrument_id == InstrumentId(101)
    assert ev.quantity == Decimal("100")
    assert ev.price == Decimal("1720.5000")
    assert ev.fees == Decimal("18.92")

    assert _stringify_excel_cell(None) == ""
    assert _stringify_excel_cell(date(2026, 6, 3)) == "2026-06-03"
    assert (
        _stringify_excel_cell(datetime(2026, 6, 3, 9, 30, 5)) == "2026-06-03 09:30:05"
    )
    assert _stringify_excel_cell(True) == "True"
    assert _stringify_excel_cell(100) == "100"

    with pytest.raises(StatementParseValidationError, match=r"invalid \.xlsx workbook"):
        decode_statement_bytes(_XLSX_MAGIC + b"corrupt-zip")

    empty_xlsx = _build_xlsx_bytes([[None, ""]])
    with pytest.raises(StatementParseValidationError, match="no non-empty rows"):
        decode_statement_bytes(empty_xlsx)


def test_decode_binary_xls_happy_and_error_paths() -> None:
    """Exercise xlrd binary .xls path with date/empty/text cells and error cases."""

    class _FakeCell:
        def __init__(self, ctype: int, value: object) -> None:
            self.ctype = ctype
            self.value = value

    class _FakeSheet:
        def __init__(self, grid: list[list[_FakeCell]]) -> None:
            self._grid = grid
            self.nrows = len(grid)
            self.ncols = len(grid[0]) if grid else 0

        def cell(self, r: int, c: int) -> _FakeCell:
            return self._grid[r][c]

    class _FakeBook:
        datemode = 0

        def __init__(self, sheets: list[_FakeSheet]) -> None:
            self._sheets = sheets

        def sheets(self) -> list[_FakeSheet]:
            return self._sheets

    header_row = [
        _FakeCell(xlrd.XL_CELL_TEXT, "成交日期"),
        _FakeCell(xlrd.XL_CELL_TEXT, "证券代码"),
        _FakeCell(xlrd.XL_CELL_TEXT, "业务名称"),
        _FakeCell(xlrd.XL_CELL_TEXT, "成交数量"),
        _FakeCell(xlrd.XL_CELL_TEXT, "成交均价"),
        _FakeCell(xlrd.XL_CELL_TEXT, "成交金额"),
    ]
    data_row = [
        _FakeCell(xlrd.XL_CELL_DATE, 46176.0),
        _FakeCell(xlrd.XL_CELL_TEXT, "600519"),
        _FakeCell(xlrd.XL_CELL_TEXT, "证券买入"),
        _FakeCell(xlrd.XL_CELL_NUMBER, 100.0),
        _FakeCell(xlrd.XL_CELL_NUMBER, 15.0),
        _FakeCell(xlrd.XL_CELL_EMPTY, ""),
    ]
    fake_book = _FakeBook([_FakeSheet([header_row, data_row])])
    with patch(
        "ditto_execution.statements.parsers.xlrd.open_workbook",
        return_value=fake_book,
    ):
        text, enc = decode_statement_bytes(_XLS_MAGIC + b"dummy-xls-payload")
    assert enc == "xls"
    assert "600519" in text

    empty_book = _FakeBook([_FakeSheet([[_FakeCell(xlrd.XL_CELL_EMPTY, "")]])])
    with (
        patch(
            "ditto_execution.statements.parsers.xlrd.open_workbook",
            return_value=empty_book,
        ),
        pytest.raises(StatementParseValidationError, match="no non-empty rows"),
    ):
        decode_statement_bytes(_XLS_MAGIC + b"empty-xls")

    with pytest.raises(
        StatementParseValidationError, match=r"invalid binary \.xls workbook"
    ):
        decode_statement_bytes(_XLS_MAGIC + b"not-a-valid-ole-stream")


def test_five_cn_broker_templates_and_special_asset_events() -> None:
    """Detect all 5 CN broker templates and classify GC001, CBs, and IPOs cleanly."""
    assert (
        _detect_cn_broker_template(["交割日期", "业务标志", "资金本次余额"]) == "huatai"
    )
    assert (
        _detect_cn_broker_template(["成交日期", "业务类型", "成交股数", "清算金额"])
        == "citic"
    )
    assert _detect_cn_broker_template(["发生日期", "业务摘要", "合同号"]) == "cms"
    assert (
        _detect_cn_broker_template(["发生日期", "发生金额", "资金余额"]) == "eastmoney"
    )
    assert (
        _detect_cn_broker_template(["成交日期", "业务名称", "成交金额"])
        == "tonghuashun"
    )

    # EastMoney template with GC001 lend/mature, CB buy/sell/convert, IPO apply/allot
    em_csv = "\n".join(
        [
            "发生日期,证券代码,证券名称,业务名称,成交数量,成交均价,成交金额,发生金额,资金余额,佣金,印花税,过户费",
            "2026-06-01,204001,GC001,融券回购,1000,2.50,100000.00,-100000.00,50000.00,1.00,0,0",
            "2026-06-02,204001,GC001,拆出质押购回,1000,2.50,100000.00,100006.85,150006.85,0,0,0",
            "2026-06-03,113050,南银转债,可转债买入,10,115.00,1150.00,-1150.50,148856.35,0.50,0,0",
            "2026-06-04,113050,南银转债,可转债卖出,5,120.00,600.00,599.50,149455.85,0.50,0,0",
            "2026-06-05,113050,南银转债,转债转股,5,100.00,500.00,0.00,149455.85,0,0,0",
            "2026-06-06,688981,中芯国际,新股申购,500,27.46,0,0,149455.85,0,0,0",
            "2026-06-07,688981,中芯国际,新股中签缴款,500,27.46,13730.00,-13730.00,135725.85,0,0,0",
        ]
    )
    res = parse_statement(
        em_csv,
        parser_format="eastmoney",
        actor="em-user",
        batch_key="em-1",
        symbol_resolver=_resolver,
    )
    assert res.broker_template == "eastmoney"
    assert res.errors == ()
    # 7 raw rows -> 2 skipped info rows (GC001 lend + IPO apply) -> 5 ledger items
    assert len(res.items) == 5
    assert any("融券回购" in w for w in res.warnings)
    assert any("新股申购" in w for w in res.warnings)

    gc_ev = res.items[0].event
    assert gc_ev.event_type is AccountEventType.INTEREST
    assert gc_ev.gross_amount == Decimal("6.85")
    assert "GC001逆回购" in gc_ev.tags

    cb_buy = res.items[1].event
    assert cb_buy.event_type is AccountEventType.BUY
    assert "可转债" in cb_buy.tags

    cb_sell = res.items[2].event
    assert cb_sell.event_type is AccountEventType.SELL
    assert "可转债" in cb_sell.tags

    cb_conv = res.items[3].event
    assert cb_conv.event_type is AccountEventType.TRANSFER_OUT
    assert "可转债转股" in cb_conv.tags

    ipo_buy = res.items[4].event
    assert ipo_buy.event_type is AccountEventType.BUY
    assert "新股中签" in ipo_buy.tags
    assert ipo_buy.instrument_id == InstrumentId(401)

    # Direct classification edges (GC001 by symbol fallback, B/S, empty, unsupported)
    assert (
        _classify_cn_operation("回购到期", raw_symbol="131810")[0]
        is AccountEventType.INTEREST
    )
    assert _classify_cn_operation("卖出", raw_symbol="204001.SH")[0] is None
    assert _classify_cn_operation("B")[0] is AccountEventType.BUY
    assert _classify_cn_operation("S")[0] is AccountEventType.SELL
    with pytest.raises(StatementParseValidationError, match="missing"):
        _classify_cn_operation("")
    with pytest.raises(StatementParseValidationError, match="unsupported"):
        _classify_cn_operation("未知业务XYZ")

    # Explicit citic/cms parser_format override
    citic_csv = (
        "成交日期,证券代码,业务类型,成交股数,成交均价,清算金额\n"
        "2026-06-01,600519,证券买入,100,10.00,1000.00\n"
    )
    res_citic = parse_statement(
        citic_csv,
        parser_format="citic",
        actor="citic",
        batch_key="c1",
        symbol_resolver=_resolver,
    )
    assert res_citic.broker_template == "citic"
    assert len(res_citic.items) == 1


def test_parse_broker_snapshot_text_header_and_headerless() -> None:
    """Parse both Chinese headered TSV/CSV broker holdings and headerless shorthand."""
    tsv = "\n".join(
        [
            "证券代码\t证券名称\t股票余额\t成本价",
            "600519.SH\t贵州茅台\t200\t1720.00",
            "\t\t\t",
            "BADROW\t异常\t-10\t0",
        ]
    )
    rows, warns = parse_broker_snapshot_text(tsv)
    assert len(rows) == 1
    assert rows[0] == BrokerPositionSnapshotInput(
        symbol_or_id="600519.SH",
        quantity=Decimal("200"),
        avg_cost=Decimal("1720.00"),
        name="贵州茅台",
    )
    assert len(warns) == 1

    shorthand = "600519.SH,300,1700.00,贵州茅台\n000001.SZ,badqty\n"
    rows2, warns2 = parse_broker_snapshot_text(shorthand)
    assert len(rows2) == 1
    assert rows2[0].quantity == Decimal("300")
    assert len(warns2) == 1

    empty_rows, empty_warns = parse_broker_snapshot_text("   \n  ")
    assert empty_rows == ()
    assert empty_warns == ()


def test_reconcile_account_snapshot_diffs_and_idempotent_drafts(tmp_path) -> None:
    """Diff broker holdings/cash against rebuilt Ditto snapshot and generate drafts."""
    snapshot = PortfolioSnapshot(
        account_id="manual-1",
        account_kind=AccountKind.MANUAL,
        as_of="2026-08-31",
        currency="CNY",
        cash=CashSnapshot(
            available=Decimal("50000.00"),
            frozen=Decimal("0.00"),
            settled=Decimal("50000.00"),
        ),
        positions=(
            PortfolioPositionSnapshot(
                instrument_id=InstrumentId(101),
                quantity=Decimal("100"),
                available_quantity=Decimal("100"),
                average_cost=Decimal("1700.0000"),
                last_price=Decimal("1720.0000"),
                market_value=Decimal("172000.00"),
                unrealized_pnl=Decimal("2000.00"),
                realized_pnl=Decimal("0.00"),
                total_fees=Decimal("20.00"),
            ),
            PortfolioPositionSnapshot(
                instrument_id=InstrumentId(102),
                quantity=Decimal("500"),
                available_quantity=Decimal("500"),
                average_cost=Decimal("10.0000"),
                last_price=Decimal("10.5000"),
                market_value=Decimal("5250.00"),
                unrealized_pnl=Decimal("250.00"),
                realized_pnl=Decimal("0.00"),
                total_fees=Decimal("5.00"),
            ),
        ),
        total_value=Decimal("227250.00"),
        unrealized_pnl=Decimal("2250.00"),
        realized_pnl=Decimal("0.00"),
        total_fees=Decimal("25.00"),
        valuation_complete=True,
        event_count=3,
        ledger_hash="hash-1",
    )

    # 1) Full match
    matched = reconcile_account_snapshot(
        as_of="2026-08-31",
        snapshot=snapshot,
        broker_cash=Decimal("50000.00"),
        broker_positions=(
            BrokerPositionSnapshotInput(
                "600519.SH", Decimal("100"), Decimal("1700.00")
            ),
            BrokerPositionSnapshotInput("000001.SZ", Decimal("500"), Decimal("10.00")),
        ),
        lookups=ReconciliationLookups(
            symbol_resolver=_resolver,
            label_lookup=_label_lookup,
        ),
    )
    assert matched.reconciled is True
    assert matched.matched_count == 2
    assert matched.mismatch_count == 0
    assert matched.adjustment_drafts == ()

    # 2) Mixed diffs: 101 mismatch (+50), 102 extra (-500), 201 missing (+1000),
    #    unresolved symbol 999999, positive cash delta (+125.50)
    res_pos = reconcile_account_snapshot(
        as_of="2026-08-31",
        snapshot=snapshot,
        broker_cash=Decimal("50125.50"),
        broker_positions=(
            BrokerPositionSnapshotInput(
                "600519.SH", Decimal("150"), Decimal("1710.00")
            ),
        ),
        snapshot_text="510300.SH,1000,4.10,沪深300ETF\n999999.SH,100,10.00,未知股",
        lookups=ReconciliationLookups(
            symbol_resolver=_resolver,
            label_lookup=_label_lookup,
        ),
    )
    assert res_pos.reconciled is False
    assert res_pos.mismatch_count == 3
    assert res_pos.unresolved_count == 1
    assert res_pos.cash_delta == Decimal("125.50")
    statuses = {d.symbol: d.status for d in res_pos.position_diffs}
    assert statuses["600519.SH"] == "qty_mismatch"
    assert statuses["000001.SZ"] == "extra_in_ditto"
    assert statuses["510300.SH"] == "missing_in_ditto"
    assert statuses["999999.SH"] == "unresolved_symbol"
    draft_types = {d.draft_id: d.event_type for d in res_pos.adjustment_drafts}
    assert draft_types["pos-101-transfer_in"] == "transfer_in"
    assert draft_types["pos-102-transfer_out"] == "transfer_out"
    assert draft_types["pos-201-transfer_in"] == "transfer_in"
    assert draft_types["cash-dividend-or-interest"] == "interest"
    assert draft_types["cash-deposit-alt"] == "deposit"

    # 3) Negative cash delta -> fee & withdrawal drafts
    res_neg = reconcile_account_snapshot(
        as_of="2026-08-31",
        snapshot=snapshot,
        broker_cash=Decimal("49950.00"),
        broker_positions=(
            BrokerPositionSnapshotInput("101", Decimal("100")),
            BrokerPositionSnapshotInput("102", Decimal("500")),
        ),
    )
    assert res_neg.cash_delta == Decimal("-50.00")
    neg_types = {d.draft_id: d.event_type for d in res_neg.adjustment_drafts}
    assert neg_types == {"cash-fee-out": "fee", "cash-withdrawal-alt": "withdrawal"}

    # 4) Validation errors
    with pytest.raises(AppCommandError, match="invalid reconciliation as_of"):
        reconcile_account_snapshot(
            as_of="not-a-date",
            snapshot=snapshot,
            broker_cash=Decimal("0"),
            broker_positions=(),
        )
    with pytest.raises(AppCommandError, match="non-negative"):
        reconcile_account_snapshot(
            as_of="2026-08-31",
            snapshot=snapshot,
            broker_cash=Decimal("-1"),
            broker_positions=(),
        )

    # 5) End-to-end handler reconciliation against SqliteAccountEventJournal
    journal = SqliteAccountEventJournal(str(tmp_path / "rec.sqlite"))
    now = datetime(2026, 8, 31, 9, 30, tzinfo=UTC)
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-e2e",
            name="对账测试账户",
            opened_at=now,
        )
    )
    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: now,
        symbol_resolver=_resolver,
        instrument_label_lookup=_label_lookup,
    )
    handler.record(
        RecordManualEventCommand(
            account_id="manual-e2e",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-01",
                settlement_date="2026-08-01",
                idempotency_key="open-1",
                actor="user",
                amount=Decimal("100000.00"),
            ),
        )
    )
    e2e = handler.reconcile_snapshot(
        account_id="manual-e2e",
        as_of="2026-08-31",
        broker_cash=Decimal("100088.50"),
        broker_positions=(),
    )
    assert e2e.reconciled is False
    assert e2e.cash_delta == Decimal("88.50")
    journal.close()


@pytest.mark.unit
def test_reconcile_missing_price_warns_and_stripped_zero_szse_resolves() -> None:
    """Missing price warns instead of price=0 draft; stripped-zero SZSE resolves."""
    snapshot = PortfolioSnapshot(
        account_id="manual-p",
        account_kind=AccountKind.MANUAL,
        as_of="2026-08-31",
        currency="CNY",
        cash=CashSnapshot(
            available=Decimal("50000"),
            frozen=Decimal("0"),
            settled=Decimal("50000"),
        ),
        positions=(),
        total_value=Decimal("50000.00"),
        unrealized_pnl=Decimal("0.00"),
        realized_pnl=Decimal("0.00"),
        total_fees=Decimal("0.00"),
        valuation_complete=True,
        event_count=1,
        ledger_hash="hash-p",
    )

    def _sz_resolver(sym: str, _td: date | None) -> int | None:
        return {
            "000001.SZ": 1_000_001,
            "002594.SZ": 1_002_594,
            "000001": 1_000_001,
            "002594": 1_002_594,
        }.get(sym)

    # 1) Stripped-zero SZSE tickers ("1" -> 000001, "2594" -> 002594) resolve via
    # symbol_resolver instead of being treated as raw instrument_id 1 / 2594;
    # and missing avg_cost without market_price_lookup emits warning (no price=0 draft).
    res_no_px = reconcile_account_snapshot(
        as_of="2026-08-31",
        snapshot=snapshot,
        broker_cash=Decimal("50000"),
        broker_positions=(
            BrokerPositionSnapshotInput(symbol_or_id="1", quantity=Decimal("100")),
            BrokerPositionSnapshotInput(symbol_or_id="2594", quantity=Decimal("200")),
        ),
        lookups=ReconciliationLookups(symbol_resolver=_sz_resolver),
    )
    by_id = {d.instrument_id: d for d in res_no_px.position_diffs}
    assert 1_000_001 in by_id
    assert 1_002_594 in by_id
    assert 1 not in by_id
    assert 2594 not in by_id
    assert not [d for d in res_no_px.adjustment_drafts if d.category == "position"]
    assert len(res_no_px.warnings) == 2
    assert all("缺少成本价与参考市价" in w for w in res_no_px.warnings)

    # 2) Valid market_price_lookup (> 0) enables committable position drafts.
    res_with_px = reconcile_account_snapshot(
        as_of="2026-08-31",
        snapshot=snapshot,
        broker_cash=Decimal("50000"),
        broker_positions=(
            BrokerPositionSnapshotInput(symbol_or_id="1", quantity=Decimal("100")),
        ),
        lookups=ReconciliationLookups(
            symbol_resolver=_sz_resolver,
            market_price_lookup=lambda iid, _as_of: (
                Decimal("12.50") if iid == 1_000_001 else None
            ),
        ),
    )
    pos_drafts = [d for d in res_with_px.adjustment_drafts if d.category == "position"]
    assert len(pos_drafts) == 1
    assert pos_drafts[0].price == Decimal("12.5000")
    assert pos_drafts[0].gross_amount == Decimal("1250.00")


@pytest.mark.unit
def test_gc001_principal_return_not_booked_as_interest_and_cb_conversion_replays(
    tmp_path,
) -> None:
    """GC001 principal rows never book as INTEREST; 2-leg CB conversion replays."""
    # 1) GC001 maturity edge cases
    gc_csv = "\n".join(
        [
            "发生日期,证券代码,证券名称,业务名称,成交数量,成交均价,成交总金额,发生金额,资金余额,佣金,印花税,过户费",
            # Blank principal with >= 10k settle_amt -> skipped, not INTEREST!
            "2026-06-02,204001,GC001,拆出质押购回,1000,2.50,,100006.85,150006.85,0,0,0",
            # Pure principal return (settle_amt == trade_amt) -> skipped!
            "2026-06-03,204001,GC001,拆出质押购回,1000,2.50,100000.00,100000.00,150000.00,0,0,0",
            # Valid maturity with alias column 成交总金额 -> net interest 5.50!
            "2026-06-04,204001,GC001,拆出质押购回,1000,2.50,100000.00,100005.50,150005.50,0,0,0",
        ]
    )
    gc_res = parse_statement(
        gc_csv,
        parser_format="eastmoney",
        actor="user",
        batch_key="gc-edge",
        symbol_resolver=_resolver,
    )
    assert gc_res.errors == ()
    assert len(gc_res.items) == 1
    assert gc_res.items[0].event.event_type is AccountEventType.INTEREST
    assert gc_res.items[0].event.gross_amount == Decimal("5.50")
    assert len(gc_res.warnings) >= 2

    # 2) Two-leg CB conversion: bond -100 (TRANSFER_OUT) + stock +850 (TRANSFER_IN)
    def _cb_resolver(sym: str, _td: date | None) -> int | None:
        return {"113050": 301, "601009": 601}.get(sym.split(".", maxsplit=1)[0])

    cb_csv = "\n".join(
        [
            "发生日期,证券代码,证券名称,业务名称,成交数量,成交均价,成交金额,发生金额,资金余额,佣金,印花税,过户费",
            "2026-06-01,113050,南银转债,可转债买入,100,100.00,10000.00,-10000.00,90000.00,0,0,0",
            "2026-06-05,113050,南银转债,可转债转股,-100,100.00,10000.00,0.00,90000.00,0,0,0",
            "2026-06-05,601009,南京银行,可转债转股,850,11.7647,10000.00,0.00,90000.00,0,0,0",
        ]
    )
    cb_res = parse_statement(
        cb_csv,
        parser_format="eastmoney",
        actor="user",
        batch_key="cb-conv-2leg",
        symbol_resolver=_cb_resolver,
    )
    assert cb_res.errors == ()
    assert cb_res.items[0].event.event_type is AccountEventType.BUY
    assert {
        int(it.event.instrument_id): it.event.event_type
        for it in cb_res.items[1:]
        if it.event.instrument_id is not None
    } == {
        301: AccountEventType.TRANSFER_OUT,
        601: AccountEventType.TRANSFER_IN,
    }
    now = datetime(2026, 6, 5, 15, 0, tzinfo=UTC)
    journal = SqliteAccountEventJournal(str(tmp_path / "cb_conv.sqlite"))
    try:
        account = CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-cb",
                name="转债账户",
                opened_at=now,
            )
        )
        handler = ManualAccountCommandHandler(journal=journal, clock=lambda: now)
        handler.record(
            RecordManualEventCommand(
                account_id="manual-cb",
                event=ManualEventInput.cash(
                    event_type="opening_cash",
                    trade_date="2026-06-01",
                    settlement_date="2026-06-01",
                    idempotency_key="open-cb-1",
                    actor="user",
                    amount=Decimal("100000.00"),
                ),
            )
        )
        for parsed in cb_res.items:
            ev = parsed.event
            handler.record(
                RecordManualEventCommand(
                    account_id="manual-cb",
                    event=ManualEventInput(
                        event_type=ev.event_type,
                        trade_date=ev.trade_date,
                        settlement_date=ev.settlement_date,
                        idempotency_key=ev.idempotency_key,
                        actor=ev.actor,
                        instrument_id=ev.instrument_id,
                        quantity=ev.quantity,
                        price=ev.price,
                        gross_amount=ev.gross_amount,
                        fees=ev.fees,
                        tax=ev.tax,
                        net_cash=ev.net_cash,
                    ),
                )
            )
        rebuilt = AccountLedgerRebuilder().rebuild(
            account=account.account,
            events=tuple(journal.list_events("manual-cb")),
            as_of="2026-06-05",
        )
        pos_by_id = {int(p.instrument_id): p.quantity for p in rebuilt.positions}
        # Bond 301 fully exited (0 shares); converted equity 601 holds 850 shares!
        assert pos_by_id.get(301, Decimal("0")) == Decimal("0")
        assert pos_by_id[601] == Decimal("850")
    finally:
        journal.close()
