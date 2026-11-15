"""Retained implementation facts, ambiguity and carried suspension marks."""

from datetime import date

import polars as pl
import pytest
from ditto_data.config.data_source import DividendDistributionRuling
from ditto_data.services.cash_dividends import (
    apply_dividend_distribution_rulings,
    cash_adjusted_suspension_marks,
    implemented_cash_dividends,
)


def test_duplicate_cash_events_collapse_but_revision_and_missing_facts_block():
    frame = pl.DataFrame(
        {
            "instrument_id": [1],
            "source_snapshot_id": ["source:1"],
            "div_proc": ["实施"],
            "record_date": [date(2020, 6, 2)],
            "ex_dividend_date": [date(2020, 6, 3)],
            "pay_date": [date(2020, 6, 5)],
            "implementation_date": [date(2020, 5, 28)],
            "gross_dividend_per_share": [1.0],
            "stock_dividend_ratio": [0.0],
        }
    )

    def select(rows):
        return implemented_cash_dividends(rows, start="2020-06-01", end="2020-06-05")

    assert select(pl.concat([frame, frame])).height == 1
    with pytest.raises(ValueError, match="conflicting dividend revisions"):
        select(
            pl.concat(
                [
                    frame,
                    frame.with_columns(pl.lit(2.0).alias("gross_dividend_per_share")),
                ]
            )
        )
    with pytest.raises(ValueError, match="implementation dates"):
        select(frame.with_columns(pl.lit(None, dtype=pl.Date).alias("pay_date")))
    with pytest.raises(ValueError, match="share accounting"):
        select(frame.with_columns(pl.lit(0.1).alias("stock_dividend_ratio")))


def test_imp_announcement_revision_variants_select_later_timestamp():
    """票 local-028：601939 2008 双行——经济事实全同、实施公告日双版本选晚。"""
    row = {
        "instrument_id": [1],
        "source_snapshot_id": ["source:1"],
        "div_proc": ["实施"],
        "record_date": [date(2008, 11, 14)],
        "ex_dividend_date": [date(2008, 11, 17)],
        "pay_date": [date(2008, 11, 25)],
        "gross_dividend_per_share": [0.1105],
        "stock_dividend_ratio": [0.0],
    }
    early = pl.DataFrame(row | {"implementation_date": [date(2008, 10, 25)]})
    late = pl.DataFrame(row | {"implementation_date": [date(2008, 11, 11)]})

    def select(rows):
        return implemented_cash_dividends(rows, start="2008-01-01", end="2008-12-31")

    selected = select(pl.concat([early, late]))
    assert selected.height == 1
    assert selected["implementation_date"].to_list() == [date(2008, 11, 11)]
    # 同 imp 孪生行（不同公告快照、事实全同）保持既有行为：最早快照存活。
    twin_early = early.with_columns(pl.lit("source:0").alias("source_snapshot_id"))
    twin_late = early.with_columns(pl.lit("source:2").alias("source_snapshot_id"))
    twins = select(pl.concat([twin_late, twin_early]))
    assert twins.height == 1
    assert twins["source_snapshot_id"].to_list() == ["source:0"]
    # 经济事实不同（同 ex 日两次不同金额主张）仍 fail-closed。
    with pytest.raises(ValueError, match="conflicting dividend revisions"):
        select(
            pl.concat(
                [
                    early,
                    late.with_columns(pl.lit(0.2).alias("gross_dividend_per_share")),
                ]
            )
        )
    # 缺实施公告日的变体行在 null 门先响亮失败（选晚坍缩的排序把 null
    # 排前，本门是它不落到坍缩的前提——correctness 轴钉住门序）。
    with pytest.raises(ValueError, match="implementation dates"):
        select(
            pl.concat(
                [
                    early,
                    late.with_columns(
                        pl.lit(None, dtype=pl.Date).alias("implementation_date")
                    ),
                ]
            )
        )


@pytest.mark.pit
def test_suspended_quote_is_adjusted_only_from_the_confirmed_ex_date():
    bars = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "trade_date": [date(2020, 6, day) for day in (2, 3, 4)],
            "valuation_date": [date(2020, 6, 1)] * 3,
            "is_valuation_only": [True] * 3,
            **{
                field: [10.0] * 3
                for field in ("open", "high", "low", "close", "pre_close")
            },
        }
    )
    result = cash_adjusted_suspension_marks(bars, ((1, date(2020, 6, 3), 1, 0),))
    assert result["close"].to_list() == [10, 9, 9]
    assert result["valuation_date"].to_list() == bars["valuation_date"].to_list()


def test_implemented_shares_require_listing_and_matched_issuer_tax_evidence():
    from ditto_data.config.data_source import DataSourceSettings, StockDistributionTerms
    from ditto_data.sources.stock_distribution_terms import (
        bind_stock_distribution_terms,
    )

    frame = pl.DataFrame(
        {
            "instrument_id": [1],
            "source_ticker": ["600000.SH"],
            "source_snapshot_id": ["source:shares"],
            "div_proc": ["实施"],
            "record_date": [date(2020, 6, 2)],
            "ex_dividend_date": [date(2020, 6, 3)],
            "pay_date": [None],
            "implementation_date": [date(2020, 5, 28)],
            "gross_dividend_per_share": [0.0],
            "stock_dividend_ratio": [0.5],
            "bonus_ratio": [0.0],
            "capitalization_ratio": [0.5],
            "share_listing_date": [date(2020, 6, 5)],
        }
    ).with_columns(pl.col("pay_date").cast(pl.Date))
    term = StockDistributionTerms.model_validate(
        {
            "source_ticker": "600000.SH",
            "record_date": "2020-06-02",
            "ex_date": "2020-06-03",
            "listing_date": "2020-06-05",
            "bonus_ratio": 0,
            "capitalization_ratio": 0.5,
            "taxable_share_income": 0,
            "announcement_date": "2020-05-28",
            "basis_url": "https://issuer.example/announcement",
        }
    )
    bound = bind_stock_distribution_terms(frame, (term,))
    settings = DataSourceSettings.model_validate(
        {"stock_distribution_terms": f"[{term.model_dump_json()}]"}
    )
    assert settings.stock_distribution_terms == (term,)
    assert (
        implemented_cash_dividends(bound, start="2020-06-01", end="2020-06-10").height
        == 1
    )
    # 票 local-029 裁决 A：无发行商税务证据（三字段全 NULL）= 无税假设放行。
    assert (
        implemented_cash_dividends(
            bind_stock_distribution_terms(frame, ()),
            start="2020-06-01",
            end="2020-06-10",
        ).height
        == 1
    )
    # 半截证据（申报应税所得却缺声明文本/公告日）仍 fail-closed。
    partial = bound.with_columns(pl.lit(None, dtype=pl.String).alias("share_tax_basis"))
    with pytest.raises(ValueError, match="tax evidence"):
        implemented_cash_dividends(partial, start="2020-06-01", end="2020-06-10")
    with pytest.raises(ValueError, match="conflicts"):
        bind_stock_distribution_terms(
            frame.with_columns(pl.lit(date(2020, 6, 8)).alias("share_listing_date")),
            (term,),
        )
    missing_bonus = frame.with_columns(
        pl.lit(None, dtype=pl.Float64).alias("bonus_ratio")
    )
    assert bind_stock_distribution_terms(missing_bonus, (term,))[
        "bonus_ratio"
    ].to_list() == [0]
    compound = frame.with_columns(
        pl.lit(0.1).alias("bonus_ratio"),
        pl.lit(0.2).alias("capitalization_ratio"),
        pl.lit(0.3).alias("stock_dividend_ratio"),
    )
    compound_term = term.model_copy(
        update={
            "bonus_ratio": 0.1,
            "capitalization_ratio": 0.2,
            "taxable_share_income": 0.1,
        }
    )
    assert bind_stock_distribution_terms(compound, (compound_term,)).height == 1
    with pytest.raises(ValueError, match="late"):
        bind_stock_distribution_terms(
            frame, (term.model_copy(update={"announcement_date": date(2020, 6, 3)}),)
        )


@pytest.mark.unit
def test_fact_free_stub_rows_drop_but_fact_bearing_rows_without_ex_still_block():
    """票 local-027：事实字段全空的「实施」占位行剔除；带任何事实
    却缺 ex 的行仍 fail-closed。"""
    stub = {
        "instrument_id": [1, 2],
        "source_snapshot_id": ["source:stub", "source:share"],
        "div_proc": ["实施", "实施"],
        "record_date": [None, date(2020, 6, 2)],
        "ex_dividend_date": [None, None],
        "pay_date": [None, None],
        "implementation_date": [None, date(2020, 5, 28)],
        "gross_dividend_per_share": [None, None],
        "stock_dividend_ratio": [None, 0.6],
        "dividend_per_share": [0.0, None],
    }
    frame = pl.DataFrame(stub)
    # 占位行单独存在：剔除后为空帧，不触发 ex 门。
    only_stub = frame.filter(pl.col("source_snapshot_id") == "source:stub")
    assert (
        implemented_cash_dividends(
            only_stub, start="2014-01-01", end="2026-01-01"
        ).height
        == 0
    )
    # 混入正常行：占位行被剔除、正常行照常选出。
    valid = {
        "instrument_id": [3],
        "source_snapshot_id": ["source:cash"],
        "div_proc": ["实施"],
        "record_date": [date(2020, 6, 2)],
        "ex_dividend_date": [date(2020, 6, 3)],
        "pay_date": [date(2020, 6, 5)],
        "implementation_date": [date(2020, 5, 28)],
        "gross_dividend_per_share": [1.0],
        "stock_dividend_ratio": [0.0],
        "dividend_per_share": [None],
    }
    mixed = pl.concat(
        [
            frame.filter(pl.col("source_snapshot_id") == "source:stub"),
            pl.DataFrame(valid),
        ],
        how="diagonal_relaxed",
    )
    selected = implemented_cash_dividends(mixed, start="2020-06-01", end="2020-06-05")
    assert selected["source_snapshot_id"].to_list() == ["source:cash"]
    # 带送转事实（ratio>0）却缺 ex：真矛盾，仍然响亮失败。
    share_only = frame.filter(pl.col("source_snapshot_id") == "source:share")
    with pytest.raises(ValueError, match="lacks ex date"):
        implemented_cash_dividends(share_only, start="2014-01-01", end="2026-01-01")


@pytest.mark.pit
def test_completed_empty_etf_announcement_frame_selects_zero_rows_without_poisoning():
    """空 fund_div 载荷经真实 transformer 路径保持 Float64，选出 0 行且不毒化合并。"""
    from ditto_data.sources.tushare.processors.mappings.capital import (
        ETF_DIVIDEND_MAPPING,
    )
    from ditto_data.sources.tushare.processors.transformer import TushareDataTransformer

    empty = TushareDataTransformer.transform(
        pl.DataFrame(), "etf_dividend", ETF_DIVIDEND_MAPPING
    ).with_columns(
        pl.lit(2_001_001, dtype=pl.Int64).alias("instrument_id"),
        pl.lit("source:empty", dtype=pl.String).alias("source_snapshot_id"),
    )
    assert empty.schema["stock_dividend_ratio"] == pl.Float64
    assert (
        implemented_cash_dividends(empty, start="2014-01-01", end="2026-01-01").height
        == 0
    )

    events = pl.DataFrame(
        {
            "instrument_id": [2_001_001],
            "source_snapshot_id": ["source:1"],
            "div_proc": ["实施"],
            "record_date": [date(2014, 1, 20)],
            "ex_dividend_date": [date(2014, 1, 21)],
            "pay_date": [date(2014, 1, 27)],
            "implementation_date": [date(2014, 1, 15)],
            "gross_dividend_per_share": [0.048],
            "stock_dividend_ratio": [0.0],
        }
    )
    merged = pl.concat([empty, events], how="diagonal_relaxed")
    assert merged.schema["stock_dividend_ratio"] == pl.Float64
    assert (
        implemented_cash_dividends(merged, start="2014-01-01", end="2014-12-31").height
        == 1
    )


def _ruling_frame(
    ex: date | None, record: date | None = date(2016, 12, 13)
) -> pl.DataFrame:
    """local-027 裁决测试帧：一条带事实缺 ex 的「实施」行。"""
    return pl.DataFrame(
        {
            "source_ticker": ["000155.SZ"],
            "div_proc": ["实施"],
            "effective_from": [date(2016, 9, 8)],
            "record_date": [record],
            "ex_dividend_date": [ex],
            "pay_date": [None],
            "implementation_date": [date(2016, 12, 10)],
            "gross_dividend_per_share": [0.0],
            "stock_dividend_ratio": [1.7021276],
            "instrument_id": [1000058],
        }
    ).cast({"record_date": pl.Date, "ex_dividend_date": pl.Date, "pay_date": pl.Date})


@pytest.mark.unit
def test_ruling_backfills_ex_date_and_drop_ruling_removes_non_distribution_rows():
    """票 local-027 数据批：裁决回填 ex / 非持有人分配剔除，未裁决行仍响亮失败。"""
    backfill = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        ex_date=date(2016, 12, 14),
        basis="adj_factor 跳变交叉验证",
    )
    filled = apply_dividend_distribution_rulings(_ruling_frame(None), (backfill,))
    assert filled["ex_dividend_date"].to_list() == [date(2016, 12, 14)]

    drop = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        basis="重整转增不向老股东除权分配(adj_factor 无跳变)",
    )
    assert apply_dividend_distribution_rulings(_ruling_frame(None), (drop,)).height == 0

    # 未匹配任何裁决的缺 ex 行：原样保留，由门保持 fail-closed。
    untouched = apply_dividend_distribution_rulings(
        _ruling_frame(None),
        (backfill.model_copy(update={"source_ticker": "600000.SH"}),),
    )
    assert untouched["ex_dividend_date"].null_count() == 1
    with pytest.raises(ValueError, match="lacks ex date"):
        implemented_cash_dividends(untouched, start="2014-01-01", end="2026-01-01")


@pytest.mark.unit
def test_ruling_anchor_by_announcement_when_record_missing():
    """record 缺失的行按 (ticker, effective_from) 公告锚匹配。"""
    ruling = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        basis="record 缺失行的公告锚裁决",
    )
    frame = _ruling_frame(None, record=None)
    assert apply_dividend_distribution_rulings(frame, (ruling,)).height == 0
    # 公告锚只作用于「实施」行：其他进度行不裁决、不剔除。
    plan = frame.with_columns(pl.lit("预案").alias("div_proc"))
    kept = apply_dividend_distribution_rulings(plan, (ruling,))
    assert kept.height == 1


@pytest.mark.unit
def test_ruling_conflict_and_twin_semantics_against_source_ex_rows():
    """同键行已带源 ex：回填裁决异值=真冲突；排除裁决只剔缺 ex 变体、
    带 ex 孪生行保留（源端双变体并存形态，如 000972 实测）。"""
    healed = _ruling_frame(date(2016, 12, 14))
    conflict = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        ex_date=date(2016, 12, 15),
        basis="异值回填",
    )
    with pytest.raises(ValueError, match="conflicts with source ex date"):
        apply_dividend_distribution_rulings(healed, (conflict,))

    drop = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        basis="非持有人分配",
    )
    # 排除裁决命中带源 ex 的行：孪生权威行保留，不误删真除权事实。
    kept = apply_dividend_distribution_rulings(healed, (drop,))
    assert kept.height == 1
    assert kept["ex_dividend_date"].to_list() == [date(2016, 12, 14)]

    # 双变体并存：缺 ex 噪声变体被剔除，带 ex 孪生行保留。
    twins = pl.concat(
        [_ruling_frame(None), _ruling_frame(date(2016, 12, 14))], how="vertical"
    )
    ruled = apply_dividend_distribution_rulings(twins, (drop,))
    assert ruled.height == 1
    assert ruled["ex_dividend_date"].to_list() == [date(2016, 12, 14)]


@pytest.mark.unit
def test_duplicate_ruling_anchors_rejected():
    first = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        ex_date=date(2016, 12, 14),
        basis="a",
    )
    with pytest.raises(ValueError, match="duplicate dividend distribution ruling"):
        apply_dividend_distribution_rulings(
            _ruling_frame(None),
            (first, first.model_copy(update={"basis": "b"})),
        )


@pytest.mark.unit
def test_drop_ruling_swallowing_distinct_events_fails_loud():
    """对抗轴 F1：同锚两条不同事实的缺 ex 事件（年度+特别分红同登记日），
    一条 drop 裁决不得静默吞掉两笔——响亮要求逐事件裁定。"""
    annual = _ruling_frame(None)
    special = _ruling_frame(None).with_columns(
        pl.lit(0.05).alias("gross_dividend_per_share")
    )
    ruling = DividendDistributionRuling(
        source_ticker="000155.SZ",
        announcement_date=date(2016, 9, 8),
        record_date=date(2016, 12, 13),
        basis="粒度不足的裁决",
    )
    with pytest.raises(ValueError, match="multiple distinct events"):
        apply_dividend_distribution_rulings(
            pl.concat([annual, special], how="vertical"), (ruling,)
        )
    # 同事件多公告行（护栏事实列一致，仅公告日异）不受护栏误伤。
    twin_announcements = pl.concat(
        [
            annual,
            annual.with_columns(pl.lit(date(2016, 9, 9)).alias("effective_from")),
        ],
        how="vertical",
    )
    assert (
        apply_dividend_distribution_rulings(twin_announcements, (ruling,)).height == 0
    )
