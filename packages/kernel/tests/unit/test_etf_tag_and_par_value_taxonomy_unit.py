"""Unit tests for kernel taxonomies (etf_taxonomy, logger_port, trade_tags)."""

from __future__ import annotations

from datetime import date

import pytest
from ditto_kernel.etf_taxonomy import (
    CANONICAL_ETF_ASSET_CLASSES,
    DEFAULT_QDII_NAV_LAG_DAYS,
    ETF_TRADING_CATEGORIES,
    classify_etf_record,
    etf_board_segment_label,
    evaluate_etf_master_eligibility,
    evaluate_orphan_etf_eligibility,
    is_lof_instrument,
    is_t0_etf_category,
    resolve_etf_asset_class_group,
    resolve_etf_board_segment,
    resolve_etf_trading_category,
)
from ditto_kernel.logger_port import NOOP_LOGGER, LoggerPort, NoOpLogger
from ditto_kernel.microstructure import (
    BSE_EXCHANGE_OPEN_DATE,
    effective_list_bound,
    resolve_instrument_microstructure,
)
from ditto_kernel.reference import (
    InstrumentMasterRow,
    default_cn_equity_par_value,
)
from ditto_kernel.trade_tags import (
    DISCIPLINE_VIOLATION_TAG_PREFIX,
    EARLY_EXIT_OVERRIDE_TAGS,
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_TRADE_EVENT,
    PRESET_TRADE_TAGS,
    TRADE_TAG_TAXONOMY,
    is_discipline_violation_tag,
    is_early_exit_override_tag,
    is_preset_trade_tag,
    normalize_trade_tags,
)


def test_etf_taxonomy_single_source_classification_and_groupings() -> None:
    assert len(CANONICAL_ETF_ASSET_CLASSES) == 6
    assert "equity" in ETF_TRADING_CATEGORIES
    assert is_lof_instrument(ticker="163406.SZ", name="兴全合润LOF", fund_type="LOF")
    assert is_lof_instrument(ticker="501018.SH", name="南方原油", fund_type=None)
    assert is_lof_instrument(ticker="510300.SH", name="混合基金", fund_type="混合型")
    assert not is_lof_instrument(ticker="510300.SH", name="沪深300ETF", fund_type="ETF")

    qdii = classify_etf_record(ticker="513100.SH", name="纳指ETF", etf_type="QDII")
    assert qdii.etf_category == "cross_border_qdii"
    assert qdii.settlement_cycle == 0
    assert qdii.nav_lag_days == DEFAULT_QDII_NAV_LAG_DAYS

    hk = classify_etf_record(
        ticker="513050.SH", name="中概互联ETF", index_name="恒生科技"
    )
    assert hk.etf_category == "hk_connect"
    assert hk.settlement_cycle == 0
    assert hk.nav_lag_days == 0

    star = classify_etf_record(ticker="588000.SH", name="科创50ETF")
    assert star.etf_category == "broad_equity"
    assert star.price_limit_rate == pytest.approx(0.20)
    assert star.settlement_cycle == 1

    gold_eq = classify_etf_record(ticker="517520.SH", name="黄金股ETF")
    assert gold_eq.etf_category == "sector_theme"
    assert gold_eq.settlement_cycle == 1

    assert is_t0_etf_category("cross_border_qdii")
    assert is_t0_etf_category("hk_connect")
    assert is_t0_etf_category("gold_commodity")
    assert is_t0_etf_category("money_market")
    assert not is_t0_etf_category("broad_equity")
    assert not is_t0_etf_category(None)

    assert resolve_etf_board_segment(None) == "equity_etf"
    assert resolve_etf_board_segment("") == "equity_etf"
    assert resolve_etf_board_segment("sector_theme") == "equity_etf"
    assert resolve_etf_board_segment("gold_commodity") == "gold_etf"
    assert resolve_etf_board_segment("hk_connect") == "cross_border_etf"
    assert resolve_etf_board_segment("money_market") == "money_etf"
    assert resolve_etf_board_segment("reit") == "reit_etf"
    assert resolve_etf_board_segment("custom_etf") == "custom_etf"

    assert resolve_etf_trading_category("bond") == "bond"
    assert resolve_etf_trading_category("cross_border_qdii") == "cross_border"
    assert resolve_etf_trading_category("commodity") == "commodity_futures"
    assert resolve_etf_trading_category("commodity_etf") == "commodity_futures"
    assert resolve_etf_trading_category("reit") is None

    assert etf_board_segment_label("gold_etf") == "黄金 ETF"
    assert etf_board_segment_label("reit_etf") == "reit_etf"

    assert (
        resolve_etf_asset_class_group("commodity", ticker="159985.SZ", name="豆粕ETF")
        == "gold_commodity"
    )

    assert (
        resolve_etf_asset_class_group(
            "hk_connect", ticker="513050.SH", name="恒生科技ETF"
        )
        == "cross_border_qdii"
    )
    assert (
        resolve_etf_asset_class_group(None, ticker="510880.SH", name="红利ETF")
        == "dividend"
    )

    # Microstructure uses single-source T+0 ETF taxonomy
    micro_qdii = resolve_instrument_microstructure(
        asset_class="etf", etf_category="cross_border_qdii"
    )
    micro_broad = resolve_instrument_microstructure(
        asset_class="etf", etf_category="broad_equity"
    )
    assert micro_qdii.settlement_days == 0
    assert micro_broad.settlement_days == 1


@pytest.mark.unit
def test_evaluate_etf_master_eligibility_rules_and_exclusions() -> None:
    target = date(2026, 12, 31)

    # Real SZSE 158xxx.SZ ETF (even without literal "ETF" in name) is ELIGIBLE.
    sz_real = evaluate_etf_master_eligibility(
        ticker="158008.SZ",
        name="华夏国证储能电池ETF",
        asset_class="etf",
        exchange="SZSE",
        etf_category="sector_theme",
        list_date=date(2024, 3, 1),
        target_date=target,
    )
    assert sz_real.eligible is True
    assert sz_real.exclusion_reasons == ()
    assert sz_real.first_exclusion_reason is None
    assert sz_real.category == "sector_theme"
    assert sz_real.asset_class_group == "sector_theme"

    no_literal_etf = evaluate_etf_master_eligibility(
        ticker="158066.SZ",
        name="某国证红利指数基金",
        asset_class="etf",
        exchange="SZSE",
        etf_category="dividend",
        list_date=date(2024, 6, 1),
        target_date=target,
    )
    assert no_literal_etf.eligible is True
    assert no_literal_etf.asset_class_group == "dividend"

    # 158008.OF is off-exchange OTC -> rejected.
    otc = evaluate_etf_master_eligibility(
        ticker="158008.OF",
        name="华夏国证储能电池",
        asset_class="etf",
        exchange="SZSE",
        etf_category="sector_theme",
        list_date=None,
        target_date=target,
    )
    assert otc.eligible is False
    assert "off_exchange_otc" in otc.exclusion_reasons
    assert "listing_date_unverified" in otc.exclusion_reasons
    assert otc.first_exclusion_reason == "off_exchange_otc"

    # 181001.SZ REIT -> rejected.
    reit = evaluate_etf_master_eligibility(
        ticker="181001.SZ",
        name="某基础设施REIT",
        asset_class="etf",
        exchange="SZSE",
        etf_category="sector_theme",
        list_date=date(2026, 9, 3),
        target_date=target,
    )
    assert reit.eligible is False
    assert reit.first_exclusion_reason == "non_etf_reit"

    # SSE REITs 508000-508099, 508600-508799, SZSE 180101-180999 -> rejected.
    for code, exch in (
        ("508000.SH", "SSE"),
        ("508601.SH", "SSE"),
        ("180101.SZ", "SZSE"),
    ):
        r = evaluate_etf_master_eligibility(
            ticker=code,
            name="测试REIT",
            asset_class="etf",
            exchange=exch,
            etf_category="sector_theme",
            list_date=date(2023, 1, 1),
            target_date=target,
        )
        assert r.eligible is False
        assert r.first_exclusion_reason == "non_etf_reit"

    # LOF / feeder fund (even with literal "ETF" in name) -> rejected.
    feeder = evaluate_etf_master_eligibility(
        ticker="510300.SH",
        name="沪深300ETF联接A",
        asset_class="etf",
        exchange="SSE",
        etf_category="broad_equity",
        list_date=date(2020, 1, 1),
        target_date=target,
    )
    assert feeder.eligible is False
    assert feeder.first_exclusion_reason == "non_etf_lof_or_feeder"

    lof = evaluate_etf_master_eligibility(
        ticker="163406.SZ",
        name="兴全合润ETF",
        asset_class="etf",
        exchange="SZSE",
        etf_category="broad_equity",
        list_date=date(2020, 1, 1),
        target_date=target,
    )
    assert lof.eligible is False
    assert lof.first_exclusion_reason == "non_etf_lof_or_feeder"

    # Structured split funds 150/151xxx.SZ -> rejected.
    split = evaluate_etf_master_eligibility(
        ticker="150153.SZ",
        name="创业板B",
        asset_class="etf",
        exchange="SZSE",
        etf_category="broad_equity",
        list_date=date(2015, 1, 1),
        target_date=target,
    )
    assert split.eligible is False
    assert split.first_exclusion_reason == "non_etf_structured"

    # Closed-end funds 500/5058xx.SH, 184xxx.SZ -> rejected.
    for code, exch in (
        ("500001.SH", "SSE"),
        ("505888.SH", "SSE"),
        ("184801.SZ", "SZSE"),
    ):
        ce = evaluate_etf_master_eligibility(
            ticker=code,
            name="封闭基金",
            asset_class="etf",
            exchange=exch,
            etf_category="broad_equity",
            list_date=date(2010, 1, 1),
            target_date=target,
        )
        assert ce.eligible is False
        assert ce.first_exclusion_reason == "non_etf_closed_end"

    # Open fund 519xxx.SH -> rejected.
    op = evaluate_etf_master_eligibility(
        ticker="519001.SH",
        name="场内申赎基金",
        asset_class="etf",
        exchange="SSE",
        etf_category="broad_equity",
        list_date=date(2015, 1, 1),
        target_date=target,
    )
    assert op.eligible is False
    assert op.first_exclusion_reason == "non_etf_open_fund"

    # Mismatched exchange/prefix (e.g., 562430 tagged SZSE).
    mismatch = evaluate_etf_master_eligibility(
        ticker="562430.SZ",
        name="某SSE前缀ETF",
        asset_class="etf",
        exchange="SZSE",
        etf_category="sector_theme",
        list_date=date(2024, 1, 1),
        target_date=target,
    )
    assert mismatch.eligible is False
    assert mismatch.first_exclusion_reason == "exchange_code_mismatch"

    # Non-6-digit retired code.
    retired = evaluate_etf_master_eligibility(
        ticker="161022!1.SZ",
        name="旧代码",
        asset_class="etf",
        exchange="SZSE",
        etf_category="sector_theme",
        list_date=date(2015, 1, 1),
        target_date=target,
    )
    assert retired.eligible is False
    assert retired.first_exclusion_reason == "retired_or_unverified_code"

    # Target-date lifecycle checks.
    no_list = evaluate_etf_master_eligibility(
        ticker="510300.SH",
        name="沪深300ETF",
        asset_class="etf",
        exchange="SSE",
        etf_category="broad_equity",
        list_date=None,
        target_date=target,
    )
    assert no_list.first_exclusion_reason == "listing_date_unverified"

    not_yet = evaluate_etf_master_eligibility(
        ticker="510300.SH",
        name="沪深300ETF",
        asset_class="etf",
        exchange="SSE",
        etf_category="broad_equity",
        list_date=date(2027, 1, 4),
        target_date=target,
    )
    assert not_yet.first_exclusion_reason == "not_yet_listed"

    delisted = evaluate_etf_master_eligibility(
        ticker="510300.SH",
        name="沪深300ETF",
        asset_class="etf",
        exchange="SSE",
        etf_category="broad_equity",
        list_date=date(2012, 5, 28),
        delist_date=date(2026, 12, 31),
        target_date=target,
    )
    assert delisted.first_exclusion_reason == "delisted"

    # Orphan bar with no master row.
    orphan = evaluate_orphan_etf_eligibility()
    assert orphan.eligible is False
    assert orphan.first_exclusion_reason == "orphan_bar_no_master"

    # Missing or unverified category does NOT silently fall back to sector_theme.
    missing_cat = evaluate_etf_master_eligibility(
        ticker="562920.SH",
        name="某ETF",
        asset_class="etf",
        exchange="SSE",
        etf_category=None,
        list_date=date(2024, 1, 1),
        target_date=target,
    )
    assert missing_cat.eligible is False
    assert missing_cat.first_exclusion_reason == "category_unverified"
    assert missing_cat.asset_class_group is None

    unknown_cat = evaluate_etf_master_eligibility(
        ticker="562920.SH",
        name="某ETF",
        asset_class="etf",
        exchange="SSE",
        etf_category="reit",
        list_date=date(2024, 1, 1),
        target_date=target,
    )
    assert unknown_cat.eligible is False
    assert unknown_cat.first_exclusion_reason == "category_unverified"
    assert unknown_cat.asset_class_group is None
    assert effective_list_bound("2020-07-27", "BSE") == BSE_EXCHANGE_OPEN_DATE
    assert effective_list_bound("2022-05-01", "BSE") == "2022-05-01"


def test_logger_port_and_noop_logger() -> None:
    noop = NoOpLogger()
    assert isinstance(noop, LoggerPort)
    assert isinstance(NOOP_LOGGER, LoggerPort)
    NOOP_LOGGER.debug("dbg", extra=1)
    NOOP_LOGGER.info("inf")
    NOOP_LOGGER.warning("warn")
    NOOP_LOGGER.error("err")

    captured: list[tuple[str, str]] = []

    class MemoryLogger:
        def debug(self, message: str, /, *args: object, **kwargs: object) -> None:
            captured.append(("debug", message))

        def info(self, message: str, /, *args: object, **kwargs: object) -> None:
            captured.append(("info", message))

        def warning(self, message: str, /, *args: object, **kwargs: object) -> None:
            captured.append(("warning", message))

        def error(self, message: str, /, *args: object, **kwargs: object) -> None:
            captured.append(("error", message))

    mem = MemoryLogger()
    assert isinstance(mem, LoggerPort)
    mem.warning("step failed")
    assert captured == [("warning", "step failed")]


def test_trade_tag_taxonomy_and_normalization() -> None:
    assert TRADE_TAG_TAXONOMY.preset_tags == PRESET_TRADE_TAGS
    assert (
        TRADE_TAG_TAXONOMY.discipline_violation_prefix
        == DISCIPLINE_VIOLATION_TAG_PREFIX
    )
    assert TRADE_TAG_TAXONOMY.early_exit_override_tags == EARLY_EXIT_OVERRIDE_TAGS
    assert is_preset_trade_tag("ICT_FVG")
    assert not is_preset_trade_tag("custom_tag")
    assert is_discipline_violation_tag("违纪_追高")
    assert not is_discipline_violation_tag("ICT_FVG")
    assert is_early_exit_override_tag("违纪_提前止盈")
    assert is_early_exit_override_tag("违纪_扛单")
    assert not is_early_exit_override_tag("违纪_追高")

    assert normalize_trade_tags([" ICT_FVG ", "违纪_追高", "ICT_FVG"]) == (
        "ICT_FVG",
        "违纪_追高",
    )
    with pytest.raises(ValueError, match="non-empty"):
        normalize_trade_tags(["   "])
    with pytest.raises(ValueError, match=str(MAX_TAG_LENGTH)):
        normalize_trade_tags(["x" * (MAX_TAG_LENGTH + 1)])
    with pytest.raises(ValueError, match=str(MAX_TAGS_PER_TRADE_EVENT)):
        normalize_trade_tags([f"tag-{i}" for i in range(MAX_TAGS_PER_TRADE_EVENT + 1)])


def test_reference_par_value_defaults_and_validation() -> None:
    assert default_cn_equity_par_value(
        ticker="601899", exchange="SSE"
    ) == pytest.approx(0.1)
    assert default_cn_equity_par_value(
        ticker="603993.SH", exchange="SH"
    ) == pytest.approx(0.2)
    assert default_cn_equity_par_value(
        ticker="600519", exchange="SSE"
    ) == pytest.approx(1.0)
    assert default_cn_equity_par_value(
        ticker="510300", exchange="SSE", asset_class="etf"
    ) == pytest.approx(1.0)

    zijin = InstrumentMasterRow(
        instrument_id=101,
        vendor_code="601899.SH",
        ticker="601899",
        name="紫金矿业",
        asset_class="stock",
        exchange="SSE",
    )
    assert zijin.par_value == pytest.approx(0.1)

    cmoc = InstrumentMasterRow(
        instrument_id=102,
        vendor_code="603993.SH",
        ticker="603993",
        name="洛阳钼业",
        asset_class="stock",
        exchange="SSE",
    )
    assert cmoc.par_value == pytest.approx(0.2)

    explicit = InstrumentMasterRow(
        instrument_id=103,
        vendor_code="600519.SH",
        ticker="600519",
        name="贵州茅台",
        asset_class="stock",
        exchange="SSE",
        par_value=1.0,
    )
    assert explicit.par_value == pytest.approx(1.0)

    with pytest.raises(ValueError, match="positive finite float"):
        InstrumentMasterRow(
            instrument_id=104,
            vendor_code="600000.SH",
            ticker="600000",
            name="浦发银行",
            asset_class="stock",
            exchange="SSE",
            par_value=0.0,
        )
