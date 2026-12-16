"""Unit tests for Stage N4D pluggable StatementParser & Tonghuashun parser."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from ditto_application.commands.statement_parsers import (
    DittoStandardCsvParser,
    TonghuashunStatementParser,
    decode_statement_bytes,
    parse_statement,
)
from ditto_portfolio.account_ledger import AccountEventType, FlowPosition


def _resolver(symbol: str, trade_date: date | None) -> int | None:
    del trade_date
    table = {
        "600519": 101,
        "600519.SH": 101,
        "000001": 102,
        "000001.SZ": 102,
        "510300": 201,
        "510300.SH": 201,
    }
    return table.get(symbol)


def test_decode_statement_bytes_supports_utf8_sig_utf8_and_gb18030() -> None:
    """Auto-detect UTF-8-SIG, UTF-8, and GBK/GB18030 encoded broker statements."""
    sample = "成交日期,证券代码,业务名称\n20250115,600519,证券买入\n"

    text_bom, enc_bom = decode_statement_bytes(sample.encode("utf-8-sig"))
    assert enc_bom == "utf-8-sig"
    assert not text_bom.startswith("\ufeff")
    assert "证券买入" in text_bom

    text_utf8, enc_utf8 = decode_statement_bytes(sample.encode("utf-8"))
    assert enc_utf8 == "utf-8"
    assert "证券买入" in text_utf8

    text_gbk, enc_gbk = decode_statement_bytes(sample.encode("gbk"))
    assert enc_gbk in ("gb18030", "gbk")
    assert "证券买入" in text_gbk


def test_tonghuashun_gbk_tsv_split_order_merge_and_full_event_classification() -> None:
    """Parse GBK TSV Tonghuashun export with split fills, corp actions & transfers."""
    tsv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t过户费\t合同编号\t备注",
            '="20250102"\t="09:05:00"\t""\t""\t银证转入\t0\t0\t100000.00\t0\t0\t0\t=""\t三方转入',
            '="20250103"\t="09:35:10"\t="600519"\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t5.00\t0\t0.10\t="HT1001"\t分笔1',
            '="20250103"\t="09:35:45"\t="600519"\t贵州茅台\t证券买入\t300\t12.00\t3600.00\t5.00\t0\t0.36\t="HT1001"\t分笔2',
            '="20250106"\t="14:15:00"\t="600519"\t贵州茅台\t证券卖出\t100\t15.00\t1500.00\t5.00\t0.75\t0.15\t="HT1002"\t部分止盈',
            '="20250107"\t""\t="600519"\t贵州茅台\t股息入账\t0\t0\t300.00\t0\t0\t0\t=""\t现金分红',
            '="20250107"\t""\t="600519"\t贵州茅台\t红股入账\t50\t0\t0\t0\t0\t0\t=""\t10送5',
            '="20250108"\t""\t="600519"\t贵州茅台\t股息红利税补缴\t0\t0\t30.00\t0\t0\t0\t=""\t差异税',
            '="20250109"\t""\t""\t""\t利息归本\t0\t0\t12.50\t0\t0\t0\t=""\t季度结息',
            '="20250110"\t="15:05:00"\t""\t""\t银证转出\t0\t0\t5000.00\t0\t0\t0\t=""\t出金',
        ]
    )
    raw_gbk = tsv.encode("gbk")

    res = parse_statement(
        raw_gbk,
        parser_format="auto",
        actor="ths-import",
        batch_key="batch-1",
        symbol_resolver=_resolver,
        merge_same_order=True,
    )

    assert res.parser_name == "tonghuashun"
    assert res.detected_encoding in ("gb18030", "gbk")
    assert res.delimiter == "\t"
    assert res.errors == ()
    assert res.merged_order_groups == 1
    # 9 raw rows -> 8 items because the 2 HT1001 partial fills merged into 1 VWAP buy
    assert len(res.items) == 8

    # 1. Bank-to-broker deposit
    dep = res.items[0].event
    assert dep.event_type is AccountEventType.DEPOSIT
    assert dep.gross_amount == Decimal("100000.00")
    assert dep.flow_position is FlowPosition.START_OF_DAY

    # 2. Merged BUY HT1001: qty=400, gross=4600, VWAP=11.5, fees=10.46, t=09:35:10
    buy_item = res.items[1]
    assert buy_item.merged_fill_count == 2
    assert buy_item.row_numbers == (3, 4)
    buy = buy_item.event
    assert buy.event_type is AccountEventType.BUY
    assert int(buy.instrument_id or 0) == 101
    assert buy.quantity == Decimal("400")
    assert buy.price == Decimal("11.5000")
    assert buy.gross_amount == Decimal("4600.00")
    assert buy.fees == Decimal("10.46")
    assert buy.tax == Decimal("0.00")
    assert buy.executed_at == "09:35:10"
    assert buy.external_reference == "HT1001"

    # 3. SELL HT1002
    sell = res.items[2].event
    assert sell.event_type is AccountEventType.SELL
    assert sell.fees == Decimal("5.15")
    assert sell.tax == Decimal("0.75")

    # 4. Cash dividend
    div = res.items[3].event
    assert div.event_type is AccountEventType.DIVIDEND
    assert int(div.instrument_id or 0) == 101
    assert div.gross_amount == Decimal("300.00")

    # 5. Bonus shares -> SPLIT
    bonus = res.items[4].event
    assert bonus.event_type is AccountEventType.SPLIT
    assert int(bonus.instrument_id or 0) == 101
    assert bonus.quantity == Decimal("50")

    # 6. Dividend tax -> TAX
    tax_ev = res.items[5].event
    assert tax_ev.event_type is AccountEventType.TAX
    assert tax_ev.gross_amount == Decimal("30.00")

    # 7. Interest
    interest = res.items[6].event
    assert interest.event_type is AccountEventType.INTEREST
    assert interest.gross_amount == Decimal("12.50")

    # 8. Bank-to-broker withdrawal
    wd = res.items[7].event
    assert wd.event_type is AccountEventType.WITHDRAWAL
    assert wd.gross_amount == Decimal("5000.00")
    assert wd.flow_position is FlowPosition.END_OF_DAY


def test_tonghuashun_fingerprint_deterministic_across_batches() -> None:
    """Fingerprints ignore batch_key; merge_same_order=False keeps separate legs."""
    csv_text = "\n".join(
        [
            "发生日期,证券代码,操作,发生数量,成交价格,发生金额,手续费,印花税,过户费,委托编号",
            "2025-01-03,000001,买入,200,10.00,2000.00,5.00,0,0.02,ORD99",
            "2025-01-03,000001,买入,200,10.50,2100.00,5.00,0,0.02,ORD99",
        ]
    )
    res_a = TonghuashunStatementParser().parse(
        csv_text,
        actor="u1",
        batch_key="batch-A",
        symbol_resolver=_resolver,
        merge_same_order=True,
    )
    res_b = TonghuashunStatementParser().parse(
        csv_text,
        actor="u1",
        batch_key="batch-B",
        symbol_resolver=_resolver,
        merge_same_order=True,
    )
    assert len(res_a.items) == 1
    assert res_a.items[0].business_fingerprint == res_b.items[0].business_fingerprint
    assert res_a.items[0].event.idempotency_key == res_b.items[0].event.idempotency_key

    res_unmerged = TonghuashunStatementParser().parse(
        csv_text,
        actor="u1",
        batch_key="batch-A",
        symbol_resolver=_resolver,
        merge_same_order=False,
    )
    assert len(res_unmerged.items) == 2
    assert res_unmerged.merged_order_groups == 0
    assert (
        res_unmerged.items[0].business_fingerprint
        != res_unmerged.items[1].business_fingerprint
    )


def test_ditto_standard_csv_parser_preserved_and_unresolved_symbol_error() -> None:
    """Standard Ditto CSV keeps compatibility; unknown THS symbol logs row error."""
    ditto_csv = "\n".join(
        [
            "event_type,trade_date,instrument_id,quantity,price,fees,executed_at",
            "buy,2025-01-03,101,100,10.00,5.00,09:35:00",
        ]
    )
    res = parse_statement(
        ditto_csv,
        parser_format="auto",
        actor="csv-user",
        batch_key="b1",
    )
    assert res.parser_name == "ditto_csv"
    assert isinstance(DittoStandardCsvParser(), object)
    assert len(res.items) == 1
    assert res.items[0].event.executed_at == "09:35:00"

    ths_unknown = (
        "成交日期,证券代码,业务名称,成交数量,成交均价,成交金额\n"
        "20250103,999999,证券买入,100,10.00,1000.00\n"
    )
    err_res = parse_statement(
        ths_unknown,
        parser_format="tonghuashun",
        actor="ths",
        batch_key="b2",
        symbol_resolver=_resolver,
    )
    assert len(err_res.items) == 0
    assert len(err_res.errors) == 1
    assert "999999" in err_res.errors[0].reason


def test_ths_parser_falls_back_to_happen_amount_when_turnover_is_zero() -> None:
    """Regression (#9): cash/dividend/tax rows with 成交金额='0.00' read 发生金额."""
    tsv = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260603\t\t\t银证转入\t0\t0.00\t0.00\t50000.00\t0\t0",
            "20260604\t600519\t贵州茅台\t股息入账\t0\t0.00\t0.00\t300.00\t0\t0",
            "20260605\t600519\t贵州茅台\t股息红利税补缴\t0\t0.00\t0.00\t-30.00\t0\t0",
            "20260606\t\t\t银证转出\t0\t0.00\t0.00\t-5000.00\t0\t0",
        ]
    )
    res = parse_statement(
        tsv,
        parser_format="tonghuashun",
        actor="ths-cash",
        batch_key="b-cash",
        symbol_resolver=_resolver,
    )
    assert res.errors == ()
    assert len(res.items) == 4
    assert [it.event.event_type for it in res.items] == [
        AccountEventType.DEPOSIT,
        AccountEventType.DIVIDEND,
        AccountEventType.TAX,
        AccountEventType.WITHDRAWAL,
    ]
    assert [it.event.gross_amount for it in res.items] == [
        Decimal("50000.00"),
        Decimal("300.00"),
        Decimal("30.00"),
        Decimal("5000.00"),
    ]


def test_ths_parser_sorts_chronologically_and_order_invariant_fingerprints() -> None:
    """Regression (#10): reverse exports sort chronologically with stable keys."""
    forward_tsv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税",
            "20260604\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t5.00\t0",
            "20260604\t10:02:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t5.00\t0",
        ]
    )
    reversed_tsv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税",
            "20260604\t10:02:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t5.00\t0",
            "20260604\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t5.00\t0",
        ]
    )
    res_fwd = parse_statement(
        forward_tsv,
        parser_format="tonghuashun",
        actor="ths",
        batch_key="b1",
        symbol_resolver=_resolver,
    )
    res_rev = parse_statement(
        reversed_tsv,
        parser_format="tonghuashun",
        actor="ths",
        batch_key="b2",
        symbol_resolver=_resolver,
    )
    assert res_fwd.errors == ()
    assert res_rev.errors == ()
    assert [it.event.executed_at for it in res_fwd.items] == ["10:01:00", "10:02:00"]
    assert [it.event.executed_at for it in res_rev.items] == ["10:01:00", "10:02:00"]
    assert [it.event.idempotency_key for it in res_fwd.items] == [
        it.event.idempotency_key for it in res_rev.items
    ]
    assert (
        res_fwd.items[0].business_fingerprint != res_fwd.items[1].business_fingerprint
    )
