"""账户历史风险派生视图：波动/回撤/区间 TWR 与缺口语义（票 777）。

纯函数层测试：直接构造历史点/分段视图，覆盖正常序列、估值缺口、
分段窗口、序列不足四类语义，禁止以 0 冒充不可计算。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from ditto_application.queries.account_risk import (
    RISK_POLICY_VERSION,
    build_account_risk_view,
)
from ditto_application.queries.history_valuation import (
    HistoryPointView,
    HistoryQuality,
    HistorySegmentView,
)

_D = Decimal
_INSTANT = datetime(2026, 3, 2, 16, 0, tzinfo=UTC)


def _point(
    day: str,
    *,
    total_value: str | None,
    period_return: str | None = None,
    segment_id: int | None = None,
    quality: tuple[HistoryQuality, ...] = (),
) -> HistoryPointView:
    return HistoryPointView(
        on_date=day,
        valuation_instant=_INSTANT.isoformat(),
        total_value=None if total_value is None else _D(total_value),
        cash=None if total_value is None else _D(total_value),
        external_flow=_D("0"),
        period_return=None if period_return is None else _D(period_return),
        cumulative_return=None,
        segment_id=segment_id,
        price_time=None,
        stale=False,
        source_snapshot_ids=(),
        quality=quality,
    )


def _gap_point(day: str) -> HistoryPointView:
    return _point(
        day,
        total_value=None,
        quality=(HistoryQuality(code="price_missing", detail="1"),),
    )


def _segment(
    segment_id: int,
    start: str,
    end: str,
    *,
    linked_return: str | None,
    closed_reason: str = "range_end",
) -> HistorySegmentView:
    return HistorySegmentView(
        segment_id=segment_id,
        start_date=start,
        end_date=end,
        start_value=_D("100"),
        end_value=_D("100"),
        linked_return=None if linked_return is None else _D(linked_return),
        closed_reason=closed_reason,
        quality=(),
    )


def test_single_segment_computes_volatility_drawdown_and_window_twr() -> None:
    # 100 → 110 → 104.5 → 115.5：日收益 +10% / -5% / +10.476190…%
    points = (
        _point("2026-03-02", total_value="100", segment_id=0),
        _point("2026-03-03", total_value="110", period_return="0.10", segment_id=0),
        _point("2026-03-04", total_value="104.5", period_return="-0.05", segment_id=0),
        _point(
            "2026-03-05",
            total_value="115.5",
            period_return="0.1047619",
            segment_id=0,
        ),
    )
    segments = (_segment(0, "2026-03-02", "2026-03-05", linked_return="0.155"),)

    risk = build_account_risk_view(points=points, segments=segments)

    assert risk.risk_policy_version == RISK_POLICY_VERSION
    assert risk.point_count == 4
    assert risk.valued_point_count == 4
    assert risk.gap_day_count == 0
    assert risk.gap_day_ratio == _D("0")
    assert risk.segment_count == 1
    assert risk.window_twr == _D("0.155")
    assert risk.window_twr_reason is None

    (leg,) = risk.segments
    assert leg.segment_id == 0
    assert leg.point_count == 4
    assert leg.return_count == 3
    # 样本标准差 × sqrt(252)（权威实现口径），此处断言有限正数与量级即可。
    assert leg.annualized_volatility is not None
    assert _D("1") < leg.annualized_volatility < _D("2")
    # 峰值 2026-03-03（110）→ 谷值 2026-03-04（104.5）：-5%。
    assert leg.max_drawdown == _D("-0.05")
    assert leg.max_drawdown_peak_date == "2026-03-03"
    assert leg.max_drawdown_trough_date == "2026-03-04"
    assert leg.window_return == _D("0.155")


def test_gap_days_are_counted_prominently_and_never_smoothed_over() -> None:
    # 5 个窗口行中 2 天缺估值：缺口日不进入分段，也不被静默跳过。
    points = (
        _point("2026-03-02", total_value="100", segment_id=0),
        _point("2026-03-03", total_value="110", period_return="0.10", segment_id=0),
        _gap_point("2026-03-04"),
        _gap_point("2026-03-05"),
        _point("2026-03-06", total_value="112", period_return="0.02", segment_id=1),
    )
    segments = (
        _segment(0, "2026-03-02", "2026-03-03", linked_return="0.10"),
        _segment(1, "2026-03-06", "2026-03-06", linked_return=None),
    )

    risk = build_account_risk_view(points=points, segments=segments)

    assert risk.point_count == 5
    assert risk.valued_point_count == 3
    assert risk.gap_day_count == 2
    assert risk.gap_day_ratio == _D("0.4")
    # 多段窗口不做跨段链接：区间 TWR 留空并说明原因。
    assert risk.segment_count == 2
    assert risk.window_twr is None
    assert risk.window_twr_reason == "segmented_window"
    # 各段照常展示：段 0 有收益链，段 1 单点不可计算（显式 None，不是 0）。
    assert risk.segments[0].return_count == 1
    assert risk.segments[0].annualized_volatility is None
    assert risk.segments[1].point_count == 1
    assert risk.segments[1].annualized_volatility is None
    assert risk.segments[1].max_drawdown is None
    assert risk.segments[1].max_drawdown_peak_date is None
    assert risk.segments[1].max_drawdown_trough_date is None


def test_insufficient_series_reports_not_computable_instead_of_zero() -> None:
    points = (_point("2026-03-02", total_value="100", segment_id=0),)
    segments = (_segment(0, "2026-03-02", "2026-03-02", linked_return=None),)

    risk = build_account_risk_view(points=points, segments=segments)

    (leg,) = risk.segments
    assert leg.point_count == 1
    assert leg.return_count == 0
    assert leg.annualized_volatility is None
    assert leg.max_drawdown is None
    assert leg.window_return is None
    # 单段但收益未知：区间 TWR 为 None 且说明 return_unknown。
    assert risk.window_twr is None
    assert risk.window_twr_reason == "return_unknown"


def test_empty_window_reports_no_valued_points() -> None:
    risk = build_account_risk_view(points=(), segments=())

    assert risk.point_count == 0
    assert risk.valued_point_count == 0
    assert risk.gap_day_count == 0
    assert risk.gap_day_ratio is None
    assert risk.segments == ()
    assert risk.window_twr is None
    assert risk.window_twr_reason == "no_valued_points"


def test_all_gap_window_reports_full_ratio_without_fabricated_series() -> None:
    points = (_gap_point("2026-03-02"), _gap_point("2026-03-03"))

    risk = build_account_risk_view(points=points, segments=())

    assert risk.point_count == 2
    assert risk.valued_point_count == 0
    assert risk.gap_day_count == 2
    assert risk.gap_day_ratio == _D("1")
    assert risk.window_twr_reason == "no_valued_points"


def test_unknown_break_limits_index_metrics_to_initial_known_chain() -> None:
    # 段内 03-05 收益未知（资金流时点未声明）：后续收益不并入指数口径，
    # 回撤只看首个已知链（100→110→104.5），波动率仍用全部可得日收益。
    points = (
        _point("2026-03-02", total_value="100", segment_id=0),
        _point("2026-03-03", total_value="110", period_return="0.10", segment_id=0),
        _point("2026-03-04", total_value="104.5", period_return="-0.05", segment_id=0),
        _point(
            "2026-03-05",
            total_value="200",
            period_return=None,
            segment_id=0,
            quality=(HistoryQuality(code="timing_unknown", detail=""),),
        ),
        _point("2026-03-06", total_value="206", period_return="0.03", segment_id=0),
    )
    segments = (_segment(0, "2026-03-02", "2026-03-06", linked_return=None),)

    risk = build_account_risk_view(points=points, segments=segments)

    (leg,) = risk.segments
    assert leg.return_count == 3
    assert leg.annualized_volatility is not None
    assert leg.max_drawdown == _D("-0.05")
    assert leg.max_drawdown_peak_date == "2026-03-03"
    assert leg.max_drawdown_trough_date == "2026-03-04"
    assert leg.window_return is None
    # 链覆盖披露（票 777 对抗轴）：指数口径只覆盖断链前 3/5 点。
    assert leg.point_count == 5
    assert leg.chain_point_count == 3
    assert risk.window_twr is None
    assert risk.window_twr_reason == "return_unknown"


def test_zero_drawdown_is_a_computed_answer_not_a_placeholder() -> None:
    # 单调上行链：回撤为 0 是真实计算结果（区别于序列不足的 None）。
    points = (
        _point("2026-03-02", total_value="100", segment_id=0),
        _point("2026-03-03", total_value="110", period_return="0.10", segment_id=0),
        _point("2026-03-04", total_value="121", period_return="0.10", segment_id=0),
    )
    segments = (_segment(0, "2026-03-02", "2026-03-04", linked_return="0.21"),)

    risk = build_account_risk_view(points=points, segments=segments)

    (leg,) = risk.segments
    assert leg.max_drawdown == _D("0")
    assert leg.max_drawdown_peak_date == "2026-03-02"
    assert leg.max_drawdown_trough_date == "2026-03-02"
