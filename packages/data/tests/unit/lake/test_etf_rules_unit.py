"""Unit tests for the Data Layer v2 ETF rule classification engine."""

from __future__ import annotations

import polars as pl
import pytest
from ditto_data.lake.etf_rules import classify_etf_rules
from ditto_kernel.etf_taxonomy import (
    ETFCategory,
    ETFRuleClassification,
    classify_etf_record,
)


@pytest.mark.unit
def test_etf_rule_engine_classifies_all_categories_and_filters_lof() -> None:
    etf_basic = pl.DataFrame(
        {
            "ts_code": [
                "510300.SH",
                "159915.SZ",
                "588000.SH",
                "511010.SH",
                "518880.SH",
                "513100.SH",
                "511990.SH",
                "513050.SH",
                "510880.SH",
                "163406.SZ",
            ],
            "name": [
                "华泰柏瑞沪深300ETF",
                "易方达创业板ETF",
                "华夏科创50ETF",
                "国泰上证5年期国债ETF",
                "华安黄金ETF",
                "国泰纳斯达克100ETF(QDII)",
                "华宝添益货币ETF",
                "易方达中概互联港股ETF",
                "华泰柏瑞红利ETF",
                "兴全合润LOF",
            ],
            "fund_type": ["ETF"] * 9 + ["LOF"],
            "index_name": [
                "沪深300指数",
                "创业板指数",
                "上证科创板50成份指数",
                "上证5年期国债指数",
                "上海黄金交易所Au99.99",
                "纳斯达克100指数",
                "活期存款利率",
                "中证海外中国互联网50指数",
                "上证红利指数",
                "",
            ],
        }
    )

    classified = classify_etf_rules(etf_basic)
    by_code = {row["ts_code"]: row for row in classified.to_dicts()}

    # LOF filtered out
    assert "163406.SZ" not in by_code
    assert classified.height == 9

    # Broad A-share equity: T+1, 10%, nav_lag=0
    assert by_code["510300.SH"]["etf_category"] == "broad_equity"
    assert by_code["510300.SH"]["settlement_cycle"] == 1
    assert by_code["510300.SH"]["price_limit_rate"] == pytest.approx(0.10)
    assert by_code["510300.SH"]["nav_lag_days"] == 0

    # ChiNext & STAR: T+1, 20%
    assert by_code["159915.SZ"]["price_limit_rate"] == pytest.approx(0.20)
    assert by_code["588000.SH"]["price_limit_rate"] == pytest.approx(0.20)

    # Bond, gold, QDII, money market, HK: T+0
    assert by_code["511010.SH"]["etf_category"] == "bond"
    assert by_code["511010.SH"]["settlement_cycle"] == 0
    assert by_code["518880.SH"]["etf_category"] == "gold_commodity"
    assert by_code["518880.SH"]["settlement_cycle"] == 0
    assert by_code["513100.SH"]["etf_category"] == "cross_border_qdii"
    assert by_code["513100.SH"]["settlement_cycle"] == 0
    assert by_code["513100.SH"]["nav_lag_days"] == 2
    assert by_code["511990.SH"]["etf_category"] == "money_market"
    assert by_code["511990.SH"]["settlement_cycle"] == 0
    assert by_code["513050.SH"]["settlement_cycle"] == 0
    assert by_code["510880.SH"]["etf_category"] == "dividend"


@pytest.mark.unit
def test_etf_rules_free_cash_flow_and_gold_equity_stay_t_plus_1() -> None:
    """Free-cash-flow and gold-mining equity ETFs must NOT be misclassified as T+0."""
    fcf: ETFRuleClassification = classify_etf_record(
        ticker="159201.SZ",
        name="华夏国证自由现金流ETF",
        index_name="国证自由现金流指数",
    )
    assert fcf.etf_category == "dividend"
    assert fcf.settlement_cycle == 1
    assert fcf.nav_lag_days == 0

    gold_stock = classify_etf_record(
        ticker="517520.SH",
        name="永赢中证沪深港黄金产业股票ETF",
        index_name="中证沪深港黄金产业股票指数",
    )
    assert gold_stock.etf_category == "sector_theme"
    assert gold_stock.settlement_cycle == 1

    gold_stock_short = classify_etf_record(
        ticker="159562.SZ",
        name="华夏黄金股ETF",
        index_name="黄金产业指数",
    )
    assert gold_stock_short.etf_category == "sector_theme"
    assert gold_stock_short.settlement_cycle == 1

    # Physical gold commodity & genuine money-market cash-management ETFs stay T+0
    gold_spot = classify_etf_record(
        ticker="518880.SH",
        name="华安黄金ETF",
        index_name="上海黄金交易所Au99.99",
    )
    assert gold_spot.etf_category == "gold_commodity"
    assert gold_spot.settlement_cycle == 0

    money_etf = classify_etf_record(
        ticker="511880.SH",
        name="银华日利现金管理货币ETF",
        index_name="七天通知存款利率",
    )
    expected_mm: ETFCategory = "money_market"
    assert money_etf.etf_category == expected_mm
    assert money_etf.settlement_cycle == 0


@pytest.mark.unit
def test_etf_rules_preserves_nullable_column_schema_beyond_100_rows() -> None:
    """Sparse nullable columns like delist_date must not fail schema inference."""
    rows = 120
    frame = pl.DataFrame(
        {
            "ts_code": [f"51{i:04d}.SH" for i in range(rows)],
            "name": ["沪深300ETF"] * rows,
            "fund_type": ["ETF"] * rows,
            "delist_date": [None] * (rows - 1) + ["20260401"],
        }
    )
    classified = classify_etf_rules(frame)
    assert classified.height == rows
    assert classified["delist_date"][-1] == "20260401"


@pytest.mark.unit
def test_etf_rules_excludes_10pct_csi_sector_indices_from_20pct_prefixes() -> None:
    """Real estate (931775) & Chengdu-Chongqing (931695) ETFs are 10%, not 20%."""
    for ts_code, name, idx_code in (
        ("512200.SH", "南方中证全指房地产ETF", "931775.CSI"),
        ("515060.SH", "华夏中证全指房地产ETF", "931775.CSI"),
        ("159623.SZ", "博时中证成渝地区双城经济圈成份ETF", "931695.CSI"),
    ):
        res = classify_etf_record(ticker=ts_code, name=name, index_code=idx_code)
        assert res.price_limit_rate == pytest.approx(0.10)

    double_innov = classify_etf_record(
        ticker="588330.SH", name="双创50ETF", index_code="931643.CSI"
    )
    assert double_innov.price_limit_rate == pytest.approx(0.20)
