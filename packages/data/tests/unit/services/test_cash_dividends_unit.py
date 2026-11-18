"""Retained implementation facts, ambiguity and carried suspension marks."""

from datetime import date

import polars as pl
import pytest
from ditto_data.config.data_source import (
    DividendAmountRuling,
    DividendDistributionRuling,
)
from ditto_data.services.cash_dividends import (
    apply_dividend_amount_rulings,
    apply_dividend_distribution_rulings,
    cash_adjusted_suspension_marks,
    implemented_cash_dividends,
)
from polars.testing import assert_frame_equal


def test_dividend_amount_rulings_keep_adjudicated_variants():
    """票 local-030：同事件经济变体裁决——keep 变体保留、缺席变体剔除、
    多笔 keep 全留；锚不到行/keep 无匹配响亮失败（配置 typo 防护）。"""
    row = {
        "source_ticker": ["002709.SZ", "002709.SZ", "601318.SH", "601318.SH"],
        "instrument_id": [1, 1, 2, 2],
        "source_snapshot_id": ["s:1", "s:2", "s:3", "s:4"],
        "div_proc": ["实施"] * 4,
        "record_date": [date(2026, 4, 28)] * 2 + [date(2018, 6, 6)] * 2,
        "ex_dividend_date": [date(2026, 4, 29)] * 2 + [date(2018, 6, 7)] * 2,
        "pay_date": [date(2026, 4, 29)] * 2 + [date(2018, 6, 7)] * 2,
        "implementation_date": [date(2026, 4, 22)] * 2 + [date(2018, 5, 31)] * 2,
        "gross_dividend_per_share": [0.1, 0.3, 0.2, 1.0],
        "stock_dividend_ratio": [0.0] * 4,
        "knowledge_date": [
            date(2026, 3, 10),
            date(2026, 4, 1),
            date(2018, 5, 24),
            date(2018, 3, 21),
        ],
    }
    frame = pl.DataFrame(row)
    # 修订撤回（002709 形态）：keep=跳变证实的 0.3，0.1 变体剔除。
    revision = DividendAmountRuling.model_validate(
        {
            "source_ticker": "002709.SZ",
            "ex_date": "2026-04-29",
            "keep": [[0.3, 0.0]],
            "basis": "adj 跳变 0.3000",
        }
    )
    restructuring = DividendAmountRuling.model_validate(
        {
            "source_ticker": "002709.SZ",
            "ex_date": "2026-04-29",
            "keep": [],
            "suspension_reference": {
                "notice_url": "https://example.com/restructuring",
                "notice_sha256": "b" * 64,
                "observed_at": "2026-11-18T10:00:00Z",
                "notice_date": "2026-04-22",
                "anchor_date": "2026-03-05",
                "anchor_close": 8.41,
                "prior_session": "2026-04-28",
                "reference_close": 7.19,
            },
            "basis": "Ordinary holders receive no shares",
        }
    )
    assert (
        apply_dividend_amount_rulings(frame, (restructuring,), end="2026-04-21").height
        == frame.height
    )
    on_record_day = apply_dividend_amount_rulings(
        frame, (restructuring,), end="2026-04-28"
    )
    assert on_record_day["source_ticker"].to_list() == ["601318.SH", "601318.SH"]
    ruled = apply_dividend_amount_rulings(frame, (revision,), end="2026-12-31")
    kept = ruled.filter(pl.col("source_ticker") == "002709.SZ")
    assert kept["gross_dividend_per_share"].to_list() == [0.3]
    # 未裁决组原样保留。
    assert ruled.filter(pl.col("source_ticker") == "601318.SH").height == 2
    # 多笔合计（601318 形态）：keep 双变体都保留。
    multi = DividendAmountRuling.model_validate(
        {
            "source_ticker": "601318.SH",
            "ex_date": "2018-06-07",
            "keep": [[0.2, 0.0], [1.0, 0.0]],
            "basis": "跳变 1.206=0.2+1.0 合计",
        }
    )
    both = apply_dividend_amount_rulings(frame, (multi,), end="2026-12-31")
    kept_multi = both.filter(pl.col("source_ticker") == "601318.SH")
    assert sorted(kept_multi["gross_dividend_per_share"].to_list()) == [0.2, 1.0]
    # 子池外 ticker（不在帧）：跳过不炸（对抗轴 F1——与 typo ticker 的
    # 区分让位于历史/子池回测的裁剪稳健；窗口内锚不到组仍响亮，见 F1 块）。
    off_pool = apply_dividend_amount_rulings(
        frame,
        (
            DividendAmountRuling.model_validate(
                {
                    "source_ticker": "000000.SZ",
                    "ex_date": "2020-01-01",
                    "keep": [[1.0, 0.0]],
                    "basis": "off pool",
                }
            ),
        ),
        end="2026-12-31",
    )
    assert off_pool.height == frame.height
    # keep 值不匹配组内任何变体：响亮失败（防配置誊写错）。
    with pytest.raises(ValueError, match="keeps no variant"):
        apply_dividend_amount_rulings(
            frame,
            (
                DividendAmountRuling.model_validate(
                    {
                        "source_ticker": "002709.SZ",
                        "ex_date": "2026-04-29",
                        "keep": [[9.9, 0.0]],
                        "basis": "typo",
                    }
                ),
            ),
            end="2026-12-31",
        )
    # 同锚重复裁决：响亮失败。
    with pytest.raises(ValueError, match="duplicate"):
        apply_dividend_amount_rulings(frame, (revision, revision), end="2026-12-31")
    # 对抗轴 F1：窗口外（ex_date > end）与子池外（ticker 不在帧）的
    # 裁决跳过不炸——历史窗口/子池回测合法；窗口内且 ticker 在帧却锚
    # 不到组仍响亮（配置 typo 防护）。
    historical = apply_dividend_amount_rulings(frame, (revision,), end="2019-12-31")
    assert historical.height == frame.height
    off_pool = DividendAmountRuling.model_validate(
        {
            "source_ticker": "999999.SZ",
            "ex_date": "2026-04-29",
            "keep": [[0.3, 0.0]],
            "basis": "subset pool",
        }
    )
    subset = apply_dividend_amount_rulings(frame, (off_pool,), end="2026-12-31")
    assert subset.height == frame.height
    in_window_missing = DividendAmountRuling.model_validate(
        {
            "source_ticker": "002709.SZ",
            "ex_date": "2026-04-30",
            "keep": [[0.3, 0.0]],
            "basis": "typo date",
        }
    )
    with pytest.raises(ValueError, match="anchors no rows"):
        apply_dividend_amount_rulings(frame, (in_window_missing,), end="2026-12-31")


def test_amount_ruling_drop_group_and_share_fact_overrides():
    """票 local-033（#766 残留清偿）：空 keep=裁定非应付事件整组剔除；
    ``share_listing_date``/``ratio_override`` 对保留的送转行做公告权威修正
    （ratio=capitalization=value、bonus=0 纯转增形）；override 落不到送转行
    或与空 keep 并用=响亮失败；修正后行可过完整门链。"""
    share_row = {
        "source_ticker": ["000981.SZ", "000981.SZ", "600634.SH", "600634.SH"],
        "instrument_id": [1, 1, 2, 2],
        "source_snapshot_id": ["s:1", "s:2", "s:3", "s:4"],
        "div_proc": ["实施"] * 4,
        "record_date": [date(2022, 2, 21)] * 2 + [date(2014, 5, 16)] * 2,
        "ex_dividend_date": [date(2022, 2, 25)] * 2 + [date(2014, 5, 19)] * 2,
        "pay_date": [None, None, None, None],
        "implementation_date": [date(2022, 2, 16)] * 2 + [date(2014, 5, 13)] * 2,
        "gross_dividend_per_share": [None, 0.0, None, 0.0],
        "stock_dividend_ratio": [1.482, 1.5849051, 0.5, 0.5],
        "bonus_ratio": [None, None, None, None],
        "capitalization_ratio": [1.482, 1.5849051, 0.5, 0.5],
        "share_listing_date": [
            date(2022, 2, 25),
            date(2022, 2, 25),
            date(2014, 8, 19),
            date(2014, 5, 20),
        ],
        "taxable_share_income": [None] * 4,
        "share_tax_basis": [None] * 4,
        "share_tax_knowledge_date": [None] * 4,
        "knowledge_date": [
            date(2020, 12, 12),
            date(2020, 11, 26),
            date(2014, 4, 22),
            date(2014, 3, 29),
        ],
    }
    frame = pl.DataFrame(share_row)
    # 空 keep：整组剔除（重整非持有人分配），未裁决组不受影响。
    drop = DividendAmountRuling.model_validate(
        {
            "source_ticker": "600634.SH",
            "ex_date": "2014-05-19",
            "keep": [],
            "basis": "重整转增不向股东分配 J=1.0",
        }
    )
    ruled = apply_dividend_amount_rulings(frame, (drop,), end="2026-12-31")
    assert ruled.filter(pl.col("source_ticker") == "600634.SH").height == 0
    assert ruled.filter(pl.col("source_ticker") == "000981.SZ").height == 2
    # ratio_override：保留总转增比变体、改判持有人实得口径；listing 修正。
    override = DividendAmountRuling.model_validate(
        {
            "source_ticker": "000981.SZ",
            "ex_date": "2022-02-25",
            "keep": [[0.0, 1.482]],
            "ratio_override": 1.2291177,
            "basis": "重整除权参考价 2.10, 股东实得 12.291177/10",
        }
    )
    fixed = apply_dividend_amount_rulings(frame, (override,), end="2026-12-31")
    kept = fixed.filter(pl.col("source_ticker") == "000981.SZ")
    assert kept.height == 1
    assert kept["stock_dividend_ratio"].to_list() == [1.2291177]
    assert kept["capitalization_ratio"].to_list() == [1.2291177]
    assert kept["bonus_ratio"].to_list() == [0.0]
    # share_listing_date：坍缩选晚行的错误上市日被公告权威覆盖。
    listing_fix = DividendAmountRuling.model_validate(
        {
            "source_ticker": "600634.SH",
            "ex_date": "2014-05-19",
            "keep": [[0.0, 0.5]],
            "share_listing_date": "2014-05-20",
            "basis": "半年报摘要 上市流通日 2014-05-20",
        }
    )
    fixed_listing = apply_dividend_amount_rulings(
        frame, (listing_fix,), end="2026-12-31"
    )
    kept_listing = fixed_listing.filter(pl.col("source_ticker") == "600634.SH")
    assert kept_listing["share_listing_date"].to_list() == [date(2014, 5, 20)]
    # 修正后的行完整过门链（listing/分解和/冲突门豁免）——两裁决同帧一次施加。
    both = apply_dividend_amount_rulings(
        frame, (override, listing_fix), end="2026-12-31"
    )
    selected = implemented_cash_dividends(both, start="2014-01-01", end="2026-12-31")
    assert selected.height == 2
    assert sorted(selected["stock_dividend_ratio"].to_list()) == [0.5, 1.2291177]
    # override 落不到送转行（keep 变体 ratio=0）：响亮失败（配置 typo 防护）。
    with pytest.raises(ValueError, match="overrides require kept share variants"):
        DividendAmountRuling.model_validate(
            {
                "source_ticker": "000981.SZ",
                "ex_date": "2022-02-25",
                "keep": [],
                "ratio_override": 1.2291177,
                "basis": "矛盾配置",
            }
        )
    # keep 命中的是纯现金腿（ratio=0）——listing 修无处可落=响亮失败。
    cash_only = pl.DataFrame(
        {
            "source_ticker": ["601318.SH"],
            "instrument_id": [3],
            "source_snapshot_id": ["s:9"],
            "div_proc": ["实施"],
            "record_date": [date(2018, 6, 6)],
            "ex_dividend_date": [date(2018, 6, 7)],
            "pay_date": [date(2018, 6, 7)],
            "implementation_date": [date(2018, 5, 31)],
            "gross_dividend_per_share": [1.2],
            "stock_dividend_ratio": [0.0],
            "bonus_ratio": [None],
            "capitalization_ratio": [None],
            "share_listing_date": [None],
            "knowledge_date": [date(2018, 5, 24)],
        }
    )
    cash_listing_fix = DividendAmountRuling.model_validate(
        {
            "source_ticker": "601318.SH",
            "ex_date": "2018-06-07",
            "keep": [[1.2, 0.0]],
            "share_listing_date": "2018-06-08",
            "basis": "keep 无送转变体",
        }
    )
    with pytest.raises(ValueError, match="target no share variants"):
        apply_dividend_amount_rulings(cash_only, (cash_listing_fix,), end="2026-12-31")
    # 对抗轴 F2：ratio_override + 多送转 keep=同除权日送转比双计，拒收。
    with pytest.raises(ValueError, match="exactly one share-bearing keep"):
        DividendAmountRuling.model_validate(
            {
                "source_ticker": "000981.SZ",
                "ex_date": "2022-02-25",
                "keep": [[0.0, 0.5], [0.0, 0.3]],
                "ratio_override": 0.4,
                "basis": "矛盾配置",
            }
        )
    # 对抗轴 F3：keep 容差互相重叠时同一物理行不得双计（响亮失败）。
    with pytest.raises(ValueError, match="keep variants overlap"):
        apply_dividend_amount_rulings(
            pl.DataFrame(
                {
                    "source_ticker": ["601318.SH"],
                    "instrument_id": [3],
                    "source_snapshot_id": ["s:9"],
                    "div_proc": ["实施"],
                    "record_date": [date(2018, 6, 6)],
                    "ex_dividend_date": [date(2018, 6, 7)],
                    "pay_date": [date(2018, 6, 7)],
                    "implementation_date": [date(2018, 5, 31)],
                    "gross_dividend_per_share": [0.5],
                    "stock_dividend_ratio": [0.0],
                    "knowledge_date": [date(2018, 5, 24)],
                }
            ),
            (
                DividendAmountRuling.model_validate(
                    {
                        "source_ticker": "601318.SH",
                        "ex_date": "2018-06-07",
                        "keep": [[0.5, 0.0], [0.5000005, 0.0]],
                        "basis": "容差重叠笔误",
                    }
                ),
            ),
            end="2026-12-31",
        )
    # announcement_date 修正：imp==record/imp==ex 噪声行改写为公告权威日
    # （源内早期变体自证），下游 Distribution 不变量终判其早于登记日。
    imp_fix = DividendAmountRuling.model_validate(
        {
            "source_ticker": "002436.SZ",
            "ex_date": "2017-05-19",
            "keep": [[0.03, 0.0]],
            "announcement_date": "2017-05-13",
            "basis": "早期变体实施公告日 2017-05-13, 晚变体 05-18==登记日为误写",
        }
    )
    cash_rows = pl.DataFrame(
        {
            "source_ticker": ["002436.SZ"] * 2,
            "instrument_id": [4, 4],
            "source_snapshot_id": ["s:10", "s:11"],
            "div_proc": ["实施"] * 2,
            "record_date": [date(2017, 5, 18)] * 2,
            "ex_dividend_date": [date(2017, 5, 19)] * 2,
            "pay_date": [date(2017, 5, 19)] * 2,
            "implementation_date": [date(2017, 5, 18), date(2017, 5, 13)],
            "gross_dividend_per_share": [0.03, 0.03],
            "stock_dividend_ratio": [0.0, 0.0],
            "knowledge_date": [date(2017, 4, 22), date(2017, 3, 31)],
        }
    )
    fixed_imp = apply_dividend_amount_rulings(cash_rows, (imp_fix,), end="2026-12-31")
    kept_imp = fixed_imp.filter(pl.col("source_ticker") == "002436.SZ")
    assert kept_imp["implementation_date"].to_list() == [date(2017, 5, 13)]
    # 对抗轴 F1：同 ticker 缺 ex 的「实施」行不被裁决消费的 ~anchor
    # null 语义静默吞掉——留给 distribution 裁决与门 fail-closed。
    null_ex = pl.DataFrame(
        {
            "source_ticker": ["600634.SH"],
            "instrument_id": [2],
            "source_snapshot_id": ["s:5"],
            "div_proc": ["实施"],
            "record_date": [None],
            "ex_dividend_date": [None],
            "pay_date": [None],
            "implementation_date": [date(2014, 5, 13)],
            "gross_dividend_per_share": [None],
            "stock_dividend_ratio": [None],
            "bonus_ratio": [None],
            "capitalization_ratio": [None],
            "share_listing_date": [None],
            "taxable_share_income": [None],
            "share_tax_basis": [None],
            "share_tax_knowledge_date": [None],
            "knowledge_date": [date(2014, 5, 13)],
        }
    )
    preserved = apply_dividend_amount_rulings(frame, (drop,), end="2026-12-31")
    mixed = apply_dividend_amount_rulings(
        pl.concat([frame, null_ex], how="vertical_relaxed"),
        (drop,),
        end="2026-12-31",
    )
    assert (
        mixed.filter(
            (pl.col("source_ticker") == "600634.SH")
            & pl.col("ex_dividend_date").is_null()
        ).height
        == 1
    )
    assert preserved.height + 1 == mixed.height


def test_same_record_multi_pay_merges_with_latest_leg_announcement_axis():
    """票 local-033 第二批：同登记日多笔分项申报合并——gross/ratio/分解列
    求和、公告轴取最晚腿（对抗轴 E1：合计应付仅在最后一腿宣告后可知）；
    同最新公告齐现的矛盾 ratio 主张按分项求和语义处理（对抗轴 W2 钉住）。"""
    legs = pl.DataFrame(
        {
            "source_ticker": ["601318.SH"] * 2,
            "instrument_id": [3, 3],
            "source_snapshot_id": ["s:annual", "s:special"],
            "div_proc": ["实施"] * 2,
            "record_date": [date(2018, 6, 6)] * 2,
            "ex_dividend_date": [date(2018, 6, 7)] * 2,
            "pay_date": [date(2018, 6, 7)] * 2,
            "implementation_date": [date(2018, 5, 1), date(2018, 5, 20)],
            "knowledge_date": [date(2018, 5, 15), date(2018, 5, 15)],
            "gross_dividend_per_share": [1.0, 0.2],
            "stock_dividend_ratio": [0.0, 0.0],
        }
    )
    merged = implemented_cash_dividends(legs, start="2018-01-01", end="2018-12-31")
    assert merged.height == 1
    assert merged["gross_dividend_per_share"].to_list() == [1.2]
    assert merged["implementation_date"].to_list() == [date(2018, 5, 20)]
    assert merged["knowledge_date"].to_list() == [date(2018, 5, 15)]
    contradiction = pl.DataFrame(
        {
            "source_ticker": ["000000.SZ"] * 2,
            "instrument_id": [9, 9],
            "source_snapshot_id": ["s:a", "s:b"],
            "div_proc": ["实施"] * 2,
            "record_date": [date(2024, 6, 13)] * 2,
            "ex_dividend_date": [date(2024, 6, 14)] * 2,
            "pay_date": [None, None],
            "implementation_date": [date(2024, 6, 7)] * 2,
            "knowledge_date": [date(2024, 4, 25)] * 2,
            "gross_dividend_per_share": [0.0, 0.0],
            "stock_dividend_ratio": [0.4, 0.5],
            "bonus_ratio": [0.0, 0.0],
            "capitalization_ratio": [0.4, 0.5],
            "share_listing_date": [date(2024, 6, 15)] * 2,
            "taxable_share_income": [None, None],
            "share_tax_basis": [None, None],
            "share_tax_knowledge_date": [None, None],
        }
    )
    summed_pair = implemented_cash_dividends(
        contradiction, start="2024-01-01", end="2024-12-31"
    )
    assert summed_pair["stock_dividend_ratio"].to_list() == [0.9]
    assert summed_pair["bonus_ratio"].to_list() == [0.0]
    assert summed_pair["capitalization_ratio"].to_list() == [0.9]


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
    # 票 local-030 语义：同一公告（最小帧公告轴退化=implementation_date
    # 相同）宣告两笔不同金额=多笔应付——票 local-033 第二批起同登记日
    # 多笔合并为一条合计应付（下游 Distribution 身份=(instrument, record)）；
    # 跨公告金额修订才 fail（net-view 专项测试钉住公告轴两态）。
    assert select(
        pl.concat(
            [
                frame,
                frame.with_columns(pl.lit(2.0).alias("gross_dividend_per_share")),
            ]
        )
    )["gross_dividend_per_share"].to_list() == [3.0]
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


def test_net_view_rows_drop_and_same_announcement_multi_pay_survive():
    """票 local-030：同公告的 net 视图行（gross/ratio/日期链全空）剔除；
    同一公告宣告多笔分红（同公告轴、金额不同）放行双行；跨公告金额
    修订仍 fail-closed（留逐事件裁定清单）。"""
    full = pl.DataFrame(
        {
            "instrument_id": [1],
            "source_snapshot_id": ["source:full"],
            "div_proc": ["实施"],
            "record_date": [date(2024, 6, 13)],
            "ex_dividend_date": [date(2024, 6, 14)],
            "pay_date": [date(2024, 6, 14)],
            "implementation_date": [date(2024, 6, 7)],
            "gross_dividend_per_share": [0.091],
            "stock_dividend_ratio": [0.0],
            "knowledge_date": [date(2024, 4, 25)],
            "dividend_per_share": [0.091],
        }
    )

    def net_view(gross: float, snapshot: str) -> pl.DataFrame:
        # 源端同公告的净额伴随行：gross/ratio/日期链全空、net 携带金额
        # （601966 形态：每次公告成对返回 gross 行 + net 行）。
        return full.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("gross_dividend_per_share"),
            pl.lit(None, dtype=pl.Float64).alias("stock_dividend_ratio"),
            pl.lit(None, dtype=pl.Date).alias("record_date"),
            pl.lit(None, dtype=pl.Date).alias("pay_date"),
            pl.lit(None, dtype=pl.Date).alias("implementation_date"),
            pl.lit(gross).alias("dividend_per_share"),
            pl.lit(snapshot).alias("source_snapshot_id"),
        )

    def select(rows):
        return implemented_cash_dividends(rows, start="2024-01-01", end="2024-12-31")

    # ① 完整行 + 同公告 net 视图行：net 行剔除，完整行照常选出。
    selected = select(pl.concat([full, net_view(0.091, "source:net")]))
    assert selected["source_snapshot_id"].to_list() == ["source:full"]
    # ② 同公告宣告两笔（同 knowledge_date、不同金额）：票 local-033 第二批
    # 起同登记日多笔合并为一条合计应付（601966/600188 形态，跳变合计口径）。
    second_pay = full.with_columns(
        pl.lit(0.286).alias("gross_dividend_per_share"),
        pl.lit("source:second").alias("source_snapshot_id"),
    )
    both = select(pl.concat([full, second_pay]))
    assert both.height == 1
    assert both["gross_dividend_per_share"].to_list() == [0.377]
    # ③ 跨公告金额修订（旧公告金额缺席最新公告=被撤回）：fail-closed
    # 等逐事件裁定（002709 0.1→0.3、000738 0.021→0.041 形态）。
    revision = second_pay.with_columns(
        pl.lit(date(2024, 5, 16)).alias("knowledge_date")
    )
    with pytest.raises(ValueError, match="conflicting dividend revisions"):
        select(pl.concat([full, revision]))
    # ③b 多笔被多个公告重复宣告（301308 形态：金额不变、公告逐次补全，
    # 最新公告变体齐现=无撤回）：放行全集，双笔都保留。
    early_partial = full.with_columns(
        pl.lit(date(2024, 3, 1)).alias("knowledge_date"),
        pl.lit("source:early").alias("source_snapshot_id"),
    )
    late_complete_a = full.with_columns(
        pl.lit(date(2024, 5, 16)).alias("knowledge_date")
    )
    late_complete_b = second_pay.with_columns(
        pl.lit(date(2024, 5, 16)).alias("knowledge_date")
    )
    reiterated = select(pl.concat([early_partial, late_complete_a, late_complete_b]))
    assert reiterated.height == 1
    assert reiterated["gross_dividend_per_share"].to_list() == [0.377]
    # ③c 单笔被多个公告重复宣告（同金额、公告轴推进）：坍缩单笔放行。
    reissued = select(pl.concat([second_pay, late_complete_b]))
    assert reissued["gross_dividend_per_share"].to_list() == [0.286]
    # ④ 孤立事件声明行（ex 有值、无可入账主张、net 带预告金额）：
    # 剔除且不触发任何门（源端残缺申报，全池 359 组实测形态）。
    orphan = net_view(0.21, "source:orphan")
    assert select(orphan).height == 0
    # ⑤ 无 knowledge_date 列的最小帧：公告轴退化用 implementation_date，
    # 旧语义不变（同 imp 多笔合并合计、跨 imp 修订 fail）。
    minimal = full.drop("knowledge_date", "dividend_per_share")
    assert select(minimal).height == 1
    assert select(
        pl.concat(
            [
                minimal,
                minimal.with_columns(pl.lit(0.5).alias("gross_dividend_per_share")),
            ]
        )
    )["gross_dividend_per_share"].to_list() == [0.591]


def test_pure_share_gross_null_fills_event_scoped_not_row_scoped():
    """票 local-030 对抗轴 F2：纯送转组 gross null≡0.0 事件级归一——
    组内存在现金行（混合拆分申报）或行带 pay_date 主张时不归一，由
    gross 门响亮失败（防现金腿静默零化/送转比双计）。"""
    from ditto_data.sources.stock_distribution_terms import (
        bind_stock_distribution_terms,
    )

    base = {
        "instrument_id": [1],
        "source_snapshot_id": ["source:share"],
        "div_proc": ["实施"],
        "record_date": [date(2024, 6, 13)],
        "ex_dividend_date": [date(2024, 6, 14)],
        "implementation_date": [date(2024, 6, 7)],
        "stock_dividend_ratio": [0.5],
        "bonus_ratio": [0.0],
        "capitalization_ratio": [0.5],
        "share_listing_date": [date(2024, 6, 15)],
    }

    def select(rows):
        return implemented_cash_dividends(
            bind_stock_distribution_terms(rows, ()),
            start="2024-01-01",
            end="2024-12-31",
        )

    # 纯送转（pay null、无现金行）：gross 归一 0.0，放行。
    pure_share = pl.DataFrame(
        base | {"pay_date": [None], "gross_dividend_per_share": [None]}
    )
    assert select(pure_share).height == 1
    # 行带 pay_date 主张（有现金支付却缺总额）：不归一，gross 门响亮。
    with_pay = pure_share.with_columns(pl.lit(date(2024, 6, 14)).alias("pay_date"))
    with pytest.raises(ValueError, match="unknown gross dividend"):
        select(with_pay)
    # 拆分申报（现金腿 ratio=0 + 送转腿 ratio>0，成分独立）：送转腿归一
    # 放行；票 local-033 第二批起同登记日两成分合并为一条（现金+送转
    # 统一事件，即 10转5派3 形态的单条 Distribution）。
    cash_row = pl.DataFrame(
        base
        | {
            "source_snapshot_id": ["source:cash"],
            "stock_dividend_ratio": [0.0],
            "bonus_ratio": [None],
            "capitalization_ratio": [None],
            "share_listing_date": [None],
            "pay_date": [date(2024, 6, 14)],
            "gross_dividend_per_share": [0.3],
        }
    )
    split = select(pl.concat([pure_share, cash_row], how="diagonal_relaxed"))
    assert split.height == 1
    assert split["gross_dividend_per_share"].to_list() == [0.3]
    assert split["stock_dividend_ratio"].to_list() == [0.5]
    # 同 ratio 孪生变体（现金行与 null 行送转比相同=null 行是该成分的
    # 未申报变体而非独立送转腿）：null 行不归一，gross 门响亮。
    twin_cash = pl.DataFrame(
        base
        | {
            "source_snapshot_id": ["source:twin"],
            "pay_date": [date(2024, 6, 14)],
            "gross_dividend_per_share": [0.3],
        }
    )
    with pytest.raises(ValueError, match="unknown gross dividend"):
        select(pl.concat([pure_share, twin_cash], how="diagonal_relaxed"))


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


@pytest.mark.pit
def test_carried_dividends_compound_per_anchor_without_per_event_rescans(monkeypatch):
    from datetime import timedelta

    first = date(2020, 1, 1)
    events = (
        *(
            (iid, first + timedelta(days=day), 0.01, 0.001)
            for iid in (1, 2)
            for day in range(2, 34)
        ),
        (1, first + timedelta(days=20), 0.3, 0.1),
    )
    rows = [
        {
            "instrument_id": iid,
            "trade_date": first + timedelta(days=day),
            "valuation_date": first + timedelta(days=day // 10 * 10),
            "is_valuation_only": day % 7 != 0,
            "source_snapshot_id": f"retained:{iid}",
            **dict.fromkeys(("open", "high", "low", "close", "pre_close"), 20.0),
        }
        for iid in (1, 2, 3)
        for day in range(1, 40)
    ][::-1]
    bars = pl.DataFrame(rows)
    expected = []
    for row in rows:
        price = 20.0
        for iid, ex, gross, shares in sorted(events, key=lambda event: event[1]):
            if (
                row["is_valuation_only"]
                and row["instrument_id"] == iid
                and row["valuation_date"] < ex <= row["trade_date"]
            ):
                price = (price - gross) / (1 + shares)
        expected.append(
            {
                **row,
                **dict.fromkeys(("open", "high", "low", "close", "pre_close"), price),
            }
        )
    collect = pl.LazyFrame.collect
    calls = 0

    def counted(frame, *args, **kwargs):
        nonlocal calls
        calls += 1
        return collect(frame, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "collect", counted)
    result = cash_adjusted_suspension_marks(bars, events)
    # Fixed query work, rather than scanning the complete bar table per event.
    assert calls <= 30
    assert_frame_equal(result, pl.DataFrame(expected), rel_tol=1e-12, abs_tol=1e-12)


@pytest.mark.pit
def test_old_dividends_are_selected_only_inside_actual_carried_anchor_intervals():
    ex_dates = [date(2020, 6, day) for day in (3, 7, 13, 19, 25)]
    facts = pl.DataFrame(
        {
            "instrument_id": [1] * 5,
            "source_ticker": ["000001.SZ"] * 5,
            "source_snapshot_id": ["retained:dividend"] * 5,
            "div_proc": ["实施"] * 5,
            "knowledge_date": [date(2020, 5, 1)] * 5,
            "implementation_date": [date(2020, 5, 1)] * 5,
            "record_date": [date(2020, 6, day) for day in (2, 6, 12, 18, 24)],
            "ex_dividend_date": ex_dates,
            "pay_date": ex_dates,
            "gross_dividend_per_share": [0.1] * 5,
            "stock_dividend_ratio": [0.0] * 5,
        }
    )
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * 3,
            "trade_date": [date(2020, 6, day) for day in (6, 14, 20)],
            "valuation_date": [date(2020, 6, day) for day in (4, 10, 10)],
            "is_valuation_only": [True, True, False],
        }
    )
    selected = implemented_cash_dividends(
        facts, start="2020-06-21", end="2020-06-30", valuation_bars=bars
    )
    assert sorted(selected["ex_dividend_date"].to_list()) == [ex_dates[2], ex_dates[4]]
    # Unknown dates cannot be proved irrelevant to either an anchor or the ledger.
    with pytest.raises(ValueError, match="implemented dividend lacks ex date"):
        implemented_cash_dividends(
            facts.with_columns(
                pl.when(pl.col("ex_dividend_date") == ex_dates[0])
                .then(None)
                .otherwise(pl.col("ex_dividend_date"))
                .alias("ex_dividend_date")
            ),
            start="2020-06-21",
            end="2020-06-30",
            valuation_bars=bars,
        )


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
    # 票 local-030：纯资本公积转增（源端不申报 bonus_ratio，1,543 组实测
    # 形态）null≡0.0 归一后放行；分解列全缺（归一后分解和≠ratio）仍 fail。
    pure_capitalization = frame.with_columns(
        pl.lit(None, dtype=pl.Float64).alias("bonus_ratio")
    )
    assert (
        implemented_cash_dividends(
            bind_stock_distribution_terms(pure_capitalization, ()),
            start="2020-06-01",
            end="2020-06-10",
        ).height
        == 1
    )
    both_missing = frame.with_columns(
        pl.lit(None, dtype=pl.Float64).alias("bonus_ratio"),
        pl.lit(None, dtype=pl.Float64).alias("capitalization_ratio"),
    )
    with pytest.raises(ValueError, match="listing/ratios"):
        implemented_cash_dividends(
            bind_stock_distribution_terms(both_missing, ()),
            start="2020-06-01",
            end="2020-06-10",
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


def test_reorganization_excludes_only_the_disclosed_nonholder_shares():
    from ditto_data.services.cash_dividends import reviewed_nonholder_distributions

    ruling = next(
        r for r in reviewed_nonholder_distributions() if r.source_ticker == "000982.SZ"
    )
    day = date(2019, 12, 25)
    frame = pl.DataFrame(
        {
            "tag": ["restructuring", "cash", "other ratio", "other record", "bonus"],
            "source_ticker": ["000982.SZ"] * 5,
            "div_proc": ["实施"] * 5,
            "record_date": [date(2019, 12, 24)] * 3
            + [date(2019, 12, 23), date(2019, 12, 24)],
            "ex_dividend_date": [day] * 5,
            "share_listing_date": [day] * 5,
            "pay_date": [None, day, None, None, None],
            "taxable_share_income": [None] * 5,
            "knowledge_date": [date(2019, 11, 14)] * 5,
            "implementation_date": [date(2019, 12, 19)] * 5,
            "stock_dividend_ratio": [1.361, 1.361, 0.2, 1.361, 1.361],
            "capitalization_ratio": [1.361, 1.361, 0.2, 1.361, 0.0],
            "bonus_ratio": [0.0] * 4 + [1.361],
            "gross_dividend_per_share": [None, 0.5, None, None, None],
            "dividend_per_share": [None] * 5,
        }
    )
    historical = apply_dividend_amount_rulings(frame, (ruling,), end="2019-12-18")
    assert historical.height == 5
    actual = apply_dividend_amount_rulings(frame, (ruling,), end="2019-12-24")
    assert actual["tag"].to_list() == ["cash", "other ratio", "other record", "bonus"]
    later_notice = frame.head(1).with_columns(
        pl.lit(date(2019, 12, 20)).alias("implementation_date")
    )
    assert (
        apply_dividend_amount_rulings(later_notice, (ruling,), end="2019-12-24").height
        == 1
    )
    net_cash = frame.head(1).with_columns(pl.lit(0.5).alias("dividend_per_share"))
    with pytest.raises(ValueError, match="unverified cash terms"):
        apply_dividend_amount_rulings(net_cash, (ruling,), end="2019-12-24")
    defects = []
    corrected = apply_dividend_amount_rulings(
        pl.concat([net_cash, frame.slice(1, 1)], how="vertical_relaxed"),
        (ruling,),
        end="2019-12-24",
        on_unverified_cash=defects.append,
    )
    assert defects[0]["dividend_per_share"].to_list() == [0.5]
    actual_cash = implemented_cash_dividends(
        corrected.with_columns(
            pl.lit(1005684).alias("instrument_id"),
            pl.lit("cash-source").alias("source_snapshot_id"),
        ),
        start="2019-12-24",
        end="2019-12-24",
    )
    assert actual_cash.select(
        "stock_dividend_ratio", "gross_dividend_per_share"
    ).rows() == [(0.0, 0.5)]
    conflict = ruling.model_copy(update={"basis": "contradictory ruling"})
    outside = frame.with_columns(pl.lit("000001.SZ").alias("source_ticker"))
    assert apply_dividend_amount_rulings(
        outside, (ruling, conflict), end="2019-12-24"
    ).equals(outside)
    with pytest.raises(ValueError, match="duplicate dividend amount ruling"):
        apply_dividend_amount_rulings(frame, (ruling, conflict), end="2019-12-24")
    different_event = frame.with_columns(
        pl.lit(date(2020, 6, 2)).alias("ex_dividend_date")
    )
    assert (
        apply_dividend_amount_rulings(
            different_event, (ruling, conflict), end="2020-06-02"
        ).height
        == 5
    )
    terms = ruling.nonholder_distribution
    assert terms
    forged = ruling.model_copy(
        update={
            "nonholder_distribution": terms.model_copy(
                update={"notice_sha256": "0" * 64}
            )
        }
    )
    with pytest.raises(ValueError, match="notice missing or checksum mismatch"):
        apply_dividend_amount_rulings(frame, (forged,), end="2019-12-24")


def test_nonholder_distribution_matches_the_disclosed_later_listing_only():
    from ditto_data.services.cash_dividends import reviewed_nonholder_distributions

    ruling = next(
        r for r in reviewed_nonholder_distributions() if r.source_ticker == "600221.SH"
    )
    day = date(2021, 12, 6)
    record = date(2021, 12, 3)
    listing = date(2021, 12, 7)
    frame = pl.DataFrame(
        {
            "source_ticker": ["600221.SH"] * 3,
            "div_proc": ["实施"] * 3,
            "record_date": [record] * 3,
            "ex_dividend_date": [day] * 3,
            "share_listing_date": [listing, day, listing],
            "pay_date": [None, None, listing],
            "taxable_share_income": [None] * 3,
            "knowledge_date": [date(2021, 11, 30)] * 3,
            "implementation_date": [date(2021, 11, 30)] * 3,
            "stock_dividend_ratio": [1.0] * 3,
            "capitalization_ratio": [1.0] * 3,
            "bonus_ratio": [0.0] * 3,
            "gross_dividend_per_share": [None, None, 0.5],
            "dividend_per_share": [None] * 3,
        }
    )
    actual = apply_dividend_amount_rulings(frame, (ruling,), end=str(record))
    assert actual.sort("share_listing_date").select(
        "share_listing_date", "stock_dividend_ratio", "gross_dividend_per_share"
    ).rows() == [
        (day, 1.0, None),
        (listing, 0.0, 0.5),
    ]
