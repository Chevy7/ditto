"""Structured Markdown Periodic Review Report Exporter (Stage N4C)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ditto_analysis.review_cockpit.brinson import BrinsonAttributionReport
from ditto_analysis.review_cockpit.tag_expectancy import TagExpectancyRow
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.contracts.intraday_tca import (
    IntradayTcaBucketLike,
    IntradayTcaLoaderPort,
    IntradayTcaReportLike,
)
from ditto_application.exceptions import AppError
from ditto_application.queries._review_brinson import benchmark_description
from ditto_application.queries.live_backtest_drift import (
    LiveBacktestDriftQueryService,
    LiveBacktestDriftView,
)
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitView,
)

__all__ = [
    "IntradayTcaBucketLike",
    "IntradayTcaReportLike",
    "MarkdownReviewExportView",
    "ReviewMarkdownExportQueryService",
    "ReviewMarkdownExportRequest",
    "render_periodic_review_markdown",
]


@dataclass(frozen=True, slots=True)
class ReviewMarkdownExportRequest:
    """Bundled request for periodic Markdown review export orchestration."""

    account_id: str
    start_date: date
    end_date: date
    paper_account_id: str | None = None
    strategy_id: str | None = None
    benchmark_index_code: str | None = None


@dataclass(frozen=True, slots=True)
class MarkdownReviewExportView:
    """Structured Markdown periodic review report export payload."""

    account_id: str
    start_date: date
    end_date: date
    filename: str
    markdown: str
    sections_included: tuple[str, ...]
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    missing_quote_instruments: tuple[int, ...] = ()
    cash_reconciled: bool = True


def _fmt_pct(val: float | None, *, signed: bool = True) -> str:
    if val is None:
        return "N/A"
    pct = val * 100.0
    return f"{pct:+.2f}%" if signed else f"{pct:.2f}%"


def _fmt_cny(val: float | None, *, signed: bool = False) -> str:
    if val is None:
        return "N/A"
    return f"¥{val:+,.2f}" if signed else f"¥{val:,.2f}"


def _fmt_num(val: float | None, digits: int = 2, *, suffix: str = "") -> str:
    if val is None:
        return "N/A"
    return f"{val:.{digits}f}{suffix}"


_NO_ATTRIBUTION = "没有可供比较的归因时段"


def _has_no_attribution(report: BrinsonAttributionReport) -> bool:
    """Use the same missing-period rule in report metadata and its returns table."""
    return (
        report.periods_count == 0
        or report.benchmark_fallback_reason == "no_active_portfolio_periods"
    )


def _render_metadata(
    cockpit: ReviewCockpitView,
    *,
    paper_account_id: str | None,
    strategy_id: str | None,
) -> list[str]:
    benchmark = (
        _NO_ATTRIBUTION
        if _has_no_attribution(cockpit.brinson)
        else benchmark_description(
            cockpit.brinson.benchmark_caliber, cockpit.brinson.benchmark_fallback_reason
        )
    )
    lines = [
        f"# Ditto 周期复盘报告 — `{cockpit.account_id}`",
        "",
        "## 0. 周期元数据",
        "",
        "| 字段 | 值 |",
        "|---|---|",
        "| 账本版本 | 最新账本修订 · 按交易日列示 · 包含事后补录与更正 |",
        f"| 账户 ID | `{cockpit.account_id}` ({cockpit.account_kind}) |",
        (
            f"| 复盘区间 | `{cockpit.start_date.isoformat()}` ~ "
            f"`{cockpit.end_date.isoformat()}` |"
        ),
        (f"| 基准指数 | `{cockpit.brinson.benchmark_index_code}` ({benchmark}) |"),
        f"| 绑定 Paper 参照账户 | `{paper_account_id}` |"
        if paper_account_id
        else "| 绑定 Paper 参照账户 | 未绑定 |",
        f"| 绑定策略 ID | `{strategy_id}` |"
        if strategy_id
        else "| 绑定策略 ID | 未绑定 |",
        (
            f"| 区间交易笔数 / 1R 有效样本 | "
            f"{cockpit.trade_count} / {cockpit.r_sample_count} |"
        ),
        (
            f"| 估值完整度 | "
            f"{
                '完整'
                if (
                    cockpit.opening_valuation_complete
                    and cockpit.ending_valuation_complete
                    and cockpit.daily_valuation_complete
                )
                else '缺价待核'
            } "
            f"(期初{'完整' if cockpit.opening_valuation_complete else '缺价'} · "
            f"期末{'完整' if cockpit.ending_valuation_complete else '缺价'} · "
            f"逐日{'完整' if cockpit.daily_valuation_complete else '有缺口'}) |"
        ),
        (
            f"| 期初 / 期末有效估值日 | "
            f"{
                cockpit.opening_quote_date.isoformat()
                if cockpit.opening_quote_date
                else '缺失/空仓'
            } / "
            f"{
                cockpit.ending_quote_date.isoformat()
                if cockpit.ending_quote_date
                else '缺失'
            } |"
        ),
        (
            f"| 期末已估值 / 应估值持仓 | "
            f"{cockpit.valued_position_count} / {cockpit.required_position_count} |"
        ),
        "",
    ]
    return lines


def _render_cash_identity(cockpit: ReviewCockpitView) -> list[str]:
    ci = cockpit.cash_identity
    if not ci.opening_valuation_complete or not ci.ending_valuation_complete:
        missing_parts: list[str] = []
        if not ci.opening_valuation_complete:
            missing_parts.append("期初缺价")
        if not ci.ending_valuation_complete:
            missing_parts.append("期末缺价")
        cash_note = "是" if ci.cash_reconciled else "否"
        status = f"缺价待核 ({'/'.join(missing_parts)}; 仅现金流水已核: {cash_note})"
    elif not ci.daily_valuation_complete:
        disc_text = f"{ci.discrepancy:.4f}" if ci.discrepancy is not None else "N/A"
        status = (
            f"端点已核 (中途存在缺价日, TWR 待核; 误差 {disc_text})"
            if ci.reconciles
            else f"存在偏差 ({_fmt_cny(ci.discrepancy, signed=True)}; 误差 {disc_text})"
        )
    elif ci.reconciles:
        disc_text = f"{ci.discrepancy:.4f}" if ci.discrepancy is not None else "0.0000"
        status = f"已闭合 (误差 {disc_text})"
    else:
        disc_text = f"{ci.discrepancy:.4f}" if ci.discrepancy is not None else "N/A"
        status = (
            f"存在偏差 ({_fmt_cny(ci.discrepancy, signed=True)}) (误差 {disc_text})"
        )
    return [
        "## 1. 资金恒等式 (期初权益 + 净外部出入金 + 扣费净盈亏 = 期末权益)",
        "",
        "| 指标 | 金额 (CNY) |",
        "|---|---:|",
        f"| 期初权益 | {_fmt_cny(ci.opening_equity)} |",
        f"| 净外部出入金 | {_fmt_cny(ci.net_external_inflow, signed=True)} |",
        f"| 扣费净盈亏 | {_fmt_cny(ci.net_pnl_after_fees, signed=True)} |",
        f"| 期末权益 | {_fmt_cny(ci.ending_equity)} |",
        f"| 权益总变动 | {_fmt_cny(ci.total_change, signed=True)} |",
        f"| 恒等式校验 | {status} |",
        "",
    ]


def _render_waterfall(cockpit: ReviewCockpitView) -> list[str]:
    lines = ["## 2. 执行 Alpha 8 步归因瀑布", ""]
    wf = cockpit.alpha_waterfall
    if wf is None:
        comp = cockpit.comparability
        missing = (
            ", ".join(comp.missing_comparators) if comp.missing_comparators else "无"
        )
        lines.extend(
            [
                (
                    f"> **三轨可比性披露**: 当前区间暂不可构成完整 Model -> Paper -> "
                    f"Manual 归因瀑布 (缺失参照: `{missing}`)."
                ),
                (
                    f"> Model 口径: `{comp.model_basis}`; "
                    f"Veto 反事实规则: `{comp.veto_counterfactual_rule}`."
                ),
                "",
            ]
        )
        return lines

    lines.extend(
        [
            (
                f"- **Model 收益**: {_fmt_pct(wf.model_return)} · "
                f"**Paper 收益**: {_fmt_pct(wf.paper_return)} · "
                f"**Manual 收益**: {_fmt_pct(wf.manual_return)}"
            ),
            (
                f"- **总偏离 (Manual - Model)**: {_fmt_pct(wf.total_gap_return)} · "
                f"闭合误差: `{wf.identity_error:.2e}`"
            ),
            "",
            "| 步骤 | 类型 | 标签 | 起始 | 变化 | 终点 | 说明 |",
            "|---:|---|---|---:|---:|---:|---|",
        ]
    )
    for st in wf.steps:
        lines.append(
            f"| {st.step_index} | {st.step_kind} | {st.label} | "
            f"{_fmt_pct(st.start_value)} | {_fmt_pct(st.delta_return)} | "
            f"{_fmt_pct(st.end_value)} | {st.detail_note} |"
        )
    lines.append("")
    return lines


def _render_brinson_table(cockpit: ReviewCockpitView) -> list[str]:
    br = cockpit.brinson
    if _has_no_attribution(br):
        return [f"> {_NO_ATTRIBUTION}", ""]
    lines = [
        "| 组合收益 | 基准收益 | 超额收益 | 行业配置 | 个股选择 | 交互项 | 残差 |",
        "|---:|---:|---:|---:|---:|---:|---:|",
        (
            f"| {_fmt_pct(br.portfolio_return)} | {_fmt_pct(br.benchmark_return)} | "
            f"{_fmt_pct(br.excess_return)} | {_fmt_pct(br.total_allocation)} | "
            f"{_fmt_pct(br.total_selection)} | {_fmt_pct(br.total_interaction)} | "
            f"{br.residual_error:.2e} |"
        ),
        "",
    ]
    if br.buckets:
        lines.extend(
            [
                (
                    "| 行业/现金桶 | 组合均权 | 基准均权 | 配置效应 | "
                    "选择效应 | 交互效应 | 合计效应 |"
                ),
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for b in br.buckets:
            lines.append(
                f"| {b.bucket} | {_fmt_pct(b.avg_portfolio_weight, signed=False)} | "
                f"{_fmt_pct(b.avg_benchmark_weight, signed=False)} | "
                f"{_fmt_pct(b.allocation_effect)} | {_fmt_pct(b.selection_effect)} | "
                f"{_fmt_pct(b.interaction_effect)} | {_fmt_pct(b.total_effect)} |"
            )
        lines.append("")

    return lines


def _render_brinson_and_style(cockpit: ReviewCockpitView) -> list[str]:
    lines = [
        "## 3. Brinson 行业/选股归因与 CNE6-Lite 六大风格归因",
        "",
        "### 3.1 Brinson-Fachler 多期 Carino 链接归因",
        "",
        *_render_brinson_table(cockpit),
    ]
    lines.extend(["### 3.2 CNE6-Lite 六大风格归因", ""])
    sa = cockpit.style_attribution
    if sa is None:
        lines.extend(
            ["> 当前区间风格面板样本不足, 暂未生成 CNE6-Lite 六大风格归因。", ""]
        )
    else:
        lines.extend(
            [
                "| 超额收益 | 申万行业贡献 | 6 风格总贡献 | 特质选股残差 | 链接误差 |",
                "|---:|---:|---:|---:|---:|",
                (
                    f"| {_fmt_pct(sa.excess_return)} | "
                    f"{_fmt_pct(sa.industry_contribution)} | "
                    f"{_fmt_pct(sa.style_total_contribution)} | "
                    f"{_fmt_pct(sa.specific_contribution)} | "
                    f"{sa.residual_error:.2e} |"
                ),
                "",
                "| 风格因子 | 平均主动暴露 (z) | 归因贡献 |",
                "|---|---:|---:|",
            ]
        )
        for s in sa.styles:
            lines.append(
                f"| {s.style} | {s.avg_active_exposure:+.3f} | "
                f"{_fmt_pct(s.contribution)} |"
            )
        lines.append("")

    if cockpit.top_contributors:
        lines.extend(
            [
                "### 3.3 持仓盈亏贡献榜",
                "",
                "| 代码 | 名称 | 行业 | 盈亏 (CNY) | 贡献 (bps) |",
                "|---|---|---|---:|---:|",
            ]
        )
        for c in cockpit.top_contributors[:10]:
            lines.append(
                f"| `{c.ticker}` | {c.name} | {c.industry} | "
                f"{_fmt_cny(c.pnl_amount, signed=True)} | {c.contribution_bps:+.1f} |"
            )
        lines.append("")
    return lines


def _render_intraday_tca(intraday_tca: IntradayTcaReportLike | None) -> list[str]:
    lines = ["## 4. 日内执行 TCA 时段统计", ""]
    if intraday_tca is None or intraday_tca.total_trades == 0:
        lines.extend(
            [
                (
                    "> 当前区间无日内精确成交时间戳 (`executed_at`) "
                    "或分钟线缓存样本, 暂未生成日内 TCA 统计。"
                ),
                "",
            ]
        )
        return lines

    eq_vwap = _fmt_num(intraday_tca.equal_weighted_vs_vwap_bps, 1, suffix=" bps")
    val_vwap = _fmt_num(intraday_tca.value_weighted_vs_vwap_bps, 1, suffix=" bps")
    cov = _fmt_pct(intraday_tca.executed_at_coverage_ratio, signed=False)
    net_ex = _fmt_cny(intraday_tca.total_net_excess_cny, signed=True)
    lines.extend(
        [
            (
                f"- 成交笔数: {intraday_tca.total_trades} "
                f"(含精确时间戳 {intraday_tca.with_executed_at_count}, 覆盖率 {cov})"
            ),
            (
                f"- 等权 vs VWAP: {eq_vwap} · 金额加权 vs VWAP: {val_vwap} · "
                f"净执行超额: {net_ex}"
            ),
            "",
            "| 盘中时段 | 笔数 | 胜率 | 等权 vs VWAP (bps) | 金额加权 vs VWAP (bps) |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for b in intraday_tca.time_buckets:
        lines.append(
            f"| {b.label} | {b.trade_count} | {_fmt_pct(b.win_rate, signed=False)} | "
            f"{_fmt_num(b.equal_weighted_vs_vwap_bps, 1)} | "
            f"{_fmt_num(b.value_weighted_vs_vwap_bps, 1)} |"
        )
    lines.append("")
    return lines


def _render_tag_expectancy(tag_stats: Sequence[TagExpectancyRow]) -> list[str]:
    lines = ["## 5. 纪律与结构标签期望 (1R 口径)", ""]
    if not tag_stats:
        lines.extend(["> 区间内暂无带标签的交易样本。", ""])
        return lines
    lines.extend(
        [
            (
                "| 标签 | 类型 | 笔数 | 胜率 | 盈亏比 | 净盈亏 | "
                "1R样本 | 期望 (R) | 平均 MAE (R) | 平均 MFE (R) |"
            ),
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in tag_stats:
        kind = "违纪" if row.is_discipline_violation else "结构/策略"
        win_s = _fmt_pct(row.win_rate, signed=False)
        lines.append(
            f"| `{row.tag}` | {kind} | {row.trade_count} | "
            f"{win_s} | {_fmt_num(row.payoff_ratio, 2)} | "
            f"{_fmt_cny(row.total_net_pnl, signed=True)} | {row.r_sample_count} | "
            f"{_fmt_num(row.expectancy_r, 2, suffix='R')} | "
            f"{_fmt_num(row.avg_mae_r, 2, suffix='R')} | "
            f"{_fmt_num(row.avg_mfe_r, 2, suffix='R')} |"
        )
    lines.append("")
    return lines


def _render_drift_summary(drift: LiveBacktestDriftView | None) -> list[str]:
    lines = ["## 6. 实盘/Paper vs 回测漂移摘要", ""]
    if drift is None:
        lines.extend(
            [
                (
                    "> 未指定绑定策略的 Paper 账户或暂无同窗回测对账数据, "
                    "本周期跳过实盘-回测漂移对账。"
                ),
                "",
            ]
        )
        return lines
    rep = drift.report
    lines.extend(
        [
            (
                f"- Paper 账户: `{drift.paper_account_id}` · "
                f"策略: `{drift.strategy_id}` v{drift.strategy_version} "
                f"(`{drift.spec_hash[:18]}...`) · 对齐交易日: {rep.aligned_days} 天"
            ),
            (
                f"- 主导漂移归因: `{rep.dominant_cause}` · "
                f"归因闭合误差: `{rep.identity_error:.2e}`"
            ),
            "",
            "| 指标 | 数值 |",
            "|---|---:|",
            f"| Paper 累计收益 | {_fmt_pct(rep.paper_cumulative_return)} |",
            f"| 同窗回测累计收益 | {_fmt_pct(rep.backtest_cumulative_return)} |",
            (
                f"| 累计总漂移 (Paper - Backtest) | "
                f"{_fmt_pct(rep.total_cumulative_drift)} |"
            ),
            f"| ① 上游历史数据修订漂移 | {_fmt_pct(rep.data_revision_drift)} |",
            f"| ② 成交价差漂移 | {_fmt_pct(rep.fill_price_spread_drift)} |",
            f"| ③ 停牌/涨跌停漏单漂移 | {_fmt_pct(rep.missed_fill_drift)} |",
            f"| ④ 未解释残差 | {_fmt_pct(rep.unexplained_residual)} |",
            "",
        ]
    )
    if rep.revision_events:
        lines.append(
            f"- 检测到 **{len(rep.revision_events)}** 条区间内历史数据修订日志 "
            "(`historical_drift_log`)."
        )
    if rep.trade_mismatches:
        lines.append(f"- 检测到 **{len(rep.trade_mismatches)}** 笔成交价差或漏单明细。")
    if rep.revision_events or rep.trade_mismatches:
        lines.append("")
    return lines


def _render_checklist(
    cockpit: ReviewCockpitView,
    tag_stats: Sequence[TagExpectancyRow],
    drift: LiveBacktestDriftView | None,
) -> list[str]:
    lines = ["## 7. 未解复查清单与下周期行动项", ""]
    items: list[str] = []

    if (
        not cockpit.opening_valuation_complete
        or not cockpit.ending_valuation_complete
        or not cockpit.daily_valuation_complete
    ):
        missing_ids = (
            ", ".join(str(iid) for iid in cockpit.missing_quote_instruments)
            or "中途交易日"
        )
        items.append(
            f"- [ ] **行情估值缺失待核**: 缺价标的 `{missing_ids}`, "
            "请核实对应开市日行情/停牌估值行后再评估完整区间损益与收益率。"
        )
    elif not cockpit.cash_identity.reconciles:
        disc = _fmt_cny(cockpit.cash_identity.discrepancy, signed=True)
        items.append(
            f"- [ ] **资金恒等式核对**: 期末权益存在 {disc} 偏差, "
            "检查漏记出入金或分红税费。"
        )
    for dev in cockpit.plan_deviations:
        obs_iso = dev.observation_date.isoformat()
        if dev.status == "confirmed_deviation":
            items.append(
                f"- [ ] **计划偏差复盘 ({obs_iso})**: 标的 `{dev.instrument_id}` — "
                f"{dev.status_note} (原计划: {dev.plan_text[:60]})."
            )
        elif dev.status == "unlinked_record":
            items.append(
                f"- [ ] **未关联计划核查 ({obs_iso})**: 标的 `{dev.instrument_id}` "
                "本期计划日后未见该标的买卖。核对是否有待登记的成交。"
            )
    for row in tag_stats:
        if row.is_discipline_violation:
            pnl_s = _fmt_cny(row.total_net_pnl, signed=True)
            items.append(
                f"- [ ] **违纪标签整改**: `{row.tag}` 触发 {row.trade_count} 次, "
                f"净盈亏 {pnl_s}, 制定事前硬规则阻断。"
            )
    if drift is not None and drift.report.dominant_cause != "aligned":
        cum_d = _fmt_pct(drift.report.total_cumulative_drift)
        items.append(
            f"- [ ] **实盘漂移复核**: 主导原因为 `{drift.report.dominant_cause}` "
            f"(累计漂移 {cum_d}), 核查滑点参数或行情修订影响。"
        )
    if not items:
        items.extend(
            [
                "- [ ] 确认下周期策略信号、仓位上限与止损 1R 纪律已就绪。",
                "- [ ] 归档本周期复盘文档并记录一条核心市场结构观察。",
            ]
        )
    lines.extend(items)
    lines.append("")
    return lines


def render_periodic_review_markdown(
    *,
    cockpit: ReviewCockpitView,
    tag_stats: Sequence[TagExpectancyRow],
    intraday_tca: IntradayTcaReportLike | None = None,
    drift: LiveBacktestDriftView | None = None,
    paper_account_id: str | None = None,
    strategy_id: str | None = None,
) -> MarkdownReviewExportView:
    """Render a complete, structured Markdown periodic review report."""
    sections = (
        "metadata",
        "cash_identity",
        "alpha_waterfall",
        "brinson_and_style_attribution",
        "intraday_tca",
        "discipline_tag_expectancy",
        "live_backtest_drift",
        "unresolved_review_checklist",
    )
    lines: list[str] = []
    lines.extend(
        _render_metadata(
            cockpit,
            paper_account_id=paper_account_id,
            strategy_id=strategy_id,
        )
    )
    lines.extend(_render_cash_identity(cockpit))
    lines.extend(_render_waterfall(cockpit))
    lines.extend(_render_brinson_and_style(cockpit))
    lines.extend(_render_intraday_tca(intraday_tca))
    lines.extend(_render_tag_expectancy(tag_stats))
    lines.extend(_render_drift_summary(drift))
    lines.extend(_render_checklist(cockpit, tag_stats, drift))

    filename = (
        f"ditto-review-{cockpit.account_id}-"
        f"{cockpit.start_date.isoformat()}-to-{cockpit.end_date.isoformat()}.md"
    )
    return MarkdownReviewExportView(
        account_id=cockpit.account_id,
        start_date=cockpit.start_date,
        end_date=cockpit.end_date,
        filename=filename,
        markdown="\n".join(lines).rstrip() + "\n",
        sections_included=sections,
        opening_valuation_complete=cockpit.opening_valuation_complete,
        ending_valuation_complete=cockpit.ending_valuation_complete,
        daily_valuation_complete=cockpit.daily_valuation_complete,
        missing_quote_instruments=cockpit.missing_quote_instruments,
        cash_reconciled=cockpit.cash_reconciled,
    )


class ReviewMarkdownExportQueryService:
    """Application read facade orchestrating periodic Markdown review export."""

    def __init__(
        self,
        *,
        cockpit_query: ReviewCockpitQueryService,
        drift_query: LiveBacktestDriftQueryService,
        intraday_tca_loader: IntradayTcaLoaderPort | None = None,
    ) -> None:
        self._cockpit_query = cockpit_query
        self._drift_query = drift_query
        self._intraday_tca_loader = intraday_tca_loader

    def export_markdown(
        self,
        request: ReviewMarkdownExportRequest,
    ) -> MarkdownReviewExportView:
        """Assemble cockpit, tags, optional intraday TCA & drift into Markdown."""
        cockpit = self._cockpit_query.get_cockpit(
            account_id=request.account_id,
            start_date=request.start_date,
            end_date=request.end_date,
            paper_account_id=request.paper_account_id,
            strategy_id=request.strategy_id,
            benchmark_index_code=request.benchmark_index_code,
        )
        tag_stats = self._cockpit_query.get_tag_stats(
            account_id=request.account_id,
            start_date=request.start_date,
            end_date=request.end_date,
        )
        tca_report: IntradayTcaReportLike | None = None
        if (
            self._intraday_tca_loader is not None
            and not is_consolidated_manual_account_id(request.account_id)
        ):
            try:
                tca_report = self._intraday_tca_loader(
                    account_id=request.account_id,
                    start_date=request.start_date,
                    end_date=request.end_date,
                )
            except (AppError, ValueError):
                tca_report = None

        drift_view: LiveBacktestDriftView | None = None
        target_paper_id = (
            request.paper_account_id
            if request.paper_account_id
            else (request.account_id if cockpit.account_kind == "paper" else None)
        )
        if target_paper_id is not None:
            try:
                drift_view = self._drift_query.get_drift(
                    paper_account_id=target_paper_id,
                    strategy_id=request.strategy_id,
                    start_date=request.start_date,
                    end_date=request.end_date,
                )
            except (AppError, ValueError):
                drift_view = None

        return render_periodic_review_markdown(
            cockpit=cockpit,
            tag_stats=tag_stats,
            intraday_tca=tca_report,
            drift=drift_view,
            paper_account_id=target_paper_id,
            strategy_id=request.strategy_id,
        )
