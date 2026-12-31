import {
	mapSevenTermConservationDtoToViewModel,
	type SevenTermConservationViewModel,
} from "../../accounts/model/account-trust-view-model";
import type {
	ReviewCockpitResponse,
	TagExpectancyRowResponse,
	TradeIntradayTcaResponse,
	TradeReplayMetricsResponse,
} from "../../api/review-cockpit";
import { reviewBenchmark } from "./review-benchmark";

export function matchesReview(
	record: Pick<ReviewCockpitResponse, "account_id" | "start_date" | "end_date">,
	scope: { readonly accountId: string; readonly startDate: string; readonly endDate: string },
) {
	return (
		record.account_id === scope.accountId && record.start_date === scope.startDate && record.end_date === scope.endDate
	);
}

/** A closed round's id names its exit. It cannot anchor an entry minute. */
export function selectReplayTrade({
	id,
	period,
	trades,
	fills,
	historical,
}: {
	readonly id: string | null;
	readonly period: "daily" | "5m";
	readonly trades: readonly TradeReplayMetricsResponse[];
	readonly fills: readonly TradeIntradayTcaResponse[] | undefined;
	readonly historical: boolean;
}) {
	if (!id) return { activeTrade: null, activeTradeTca: null };
	const fill = fills?.find((item) => item.trade_id === id) ?? null;
	if (period === "5m") return { activeTrade: fill, activeTradeTca: fill };
	const activeTrade = trades.find((item) => item.trade_id === id) ?? null;
	const matchesEntry =
		!historical &&
		activeTrade &&
		!activeTrade.is_closed &&
		activeTrade.exit_date == null &&
		fill?.side === "buy" &&
		fill.instrument_id === activeTrade.instrument_id &&
		fill.trade_date === activeTrade.entry_date &&
		fill.fill_price === activeTrade.entry_price;
	return { activeTrade, activeTradeTca: matchesEntry ? fill : null };
}

export interface ReviewPerformanceMetricsViewModel {
	readonly twrRate: number | null;
	readonly mwrXirrRate: number | null;
	readonly conservation: SevenTermConservationViewModel | null;
}

export function mapReviewPerformanceMetrics(
	cockpit: ReviewCockpitResponse | undefined,
): ReviewPerformanceMetricsViewModel {
	if (!cockpit) {
		return { twrRate: null, mwrXirrRate: null, conservation: null };
	}
	return {
		twrRate: cockpit.twr_rate ?? null,
		mwrXirrRate: cockpit.mwr_xirr_rate ?? null,
		conservation: cockpit.equity_conservation
			? mapSevenTermConservationDtoToViewModel(cockpit.equity_conservation)
			: null,
	};
}

export type ReviewTabId = "attribution" | "tca" | "tags" | "blind";
export type ReviewPeriodPreset = "week" | "month" | "quarter" | "custom";

export const REVIEW_TAB_OPTIONS: readonly {
	readonly value: ReviewTabId;
	readonly label: string;
	readonly testId: string;
}[] = [
	{ value: "attribution", label: "三账户归因", testId: "review-tab-attribution" },
	{ value: "tca", label: "日内成本 TCA", testId: "review-tab-tca" },
	{ value: "tags", label: "纪律标签", testId: "review-tab-tags" },
	{ value: "blind", label: "独立盲测", testId: "review-tab-blind" },
];

export const MISSING_COMPARATOR_LABELS: Readonly<Record<string, string>> = {
	opening_quote_missing: "期初持仓缺有效收盘价",
	ending_quote_missing: "期末持仓缺有效收盘价",
	paper_account_id: "独立 Paper 模拟账户",
	paper_account_missing: "请在三轨对照中选择独立的 Paper 账户",
	paper_account_not_independent: "Paper 对照与当前账户相同，请换一个独立账户",
	paper_account_not_found: "找不到所选 Paper 账户，请重新选择",
	paper_account_wrong_kind: "所选对照不是 Paper 模拟账户，请重新选择",
	paper_period_return_unavailable: "所选 Paper 账户在当前区间缺少收益，请核对日期或更换账户",
	manual_period_return_unavailable: "当前实盘账户在此区间缺少收益，请核对日期和流水",
	strategy_id: "对照 Model 策略基线",
	model_strategy_missing: "请在三轨对照中选择 Model 策略",
	model_strategy_not_found: "找不到所选 Model 策略，请重新选择",
	model_period_return_unavailable: "所选 Model 策略在当前区间缺少收益，请调整日期或更换策略",
	model_signals: "区间内 Model 策略调仓信号",
	model_signals_missing: "区间内 Model 策略调仓信号",
	paper_history: "区间内 Paper 账户净值历史",
	paper_history_missing: "区间内 Paper 账户净值历史",
};

export const BENCHMARK_INDEX_OPTIONS: readonly { readonly code: string; readonly label: string }[] = [
	{ code: "", label: "基准：自动匹配策略池" },
	{ code: "000300.SH", label: "沪深 300 (000300.SH)" },
	{ code: "000905.SH", label: "中证 500 (000905.SH)" },
	{ code: "000852.SH", label: "中证 1000 (000852.SH)" },
];

export function isoDateOffset(anchorIso: string, deltaDays: number): string {
	const d = new Date(`${anchorIso}T00:00:00Z`);
	if (Number.isNaN(d.getTime())) return anchorIso;
	d.setUTCDate(d.getUTCDate() + deltaDays);
	return d.toISOString().slice(0, 10);
}

export function fmtReviewMoney(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "待核";
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: 2 }).format(val);
}

export function fmtReviewSignedMoney(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "待核";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${fmtReviewMoney(Math.abs(val))}`;
}

export function fmtReviewSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

export function fmtReviewSignedPp(val: number): string {
	const pp = val * 100;
	if (Math.abs(pp) <= 0.005) return "0.00 pp";
	const sign = pp > 0 ? "+" : "−";
	return `${sign}${Math.abs(pp).toFixed(2)} pp`;
}

export function buildReviewConclusionHeadline(cockpit: ReviewCockpitResponse | undefined): {
	readonly title: string;
	readonly subtitle: string;
} {
	if (!cockpit) {
		return {
			title: "深度复盘与执行归因",
			subtitle: "三轨对照、日内 TCA、PA/ICT/威科夫纪律期望与独立反偷看盲测",
		};
	}
	const ci = cockpit.cash_identity;
	const valuationComplete = (ci.opening_valuation_complete ?? true) && (ci.ending_valuation_complete ?? true);
	const dailyComplete = ci.daily_valuation_complete ?? true;
	const pnl = ci.net_pnl_after_fees;
	if (!valuationComplete || pnl === null) {
		const missingCount = ci.missing_quote_instruments?.length ?? 0;
		const missingSides = [
			!(ci.opening_valuation_complete ?? true) ? "期初" : null,
			!(ci.ending_valuation_complete ?? true) ? "期末" : null,
		]
			.filter(Boolean)
			.join("与");
		return {
			title: `${missingSides || "端点"}估值缺价 · 周期盈亏待核`,
			subtitle: `${ci.cash_reconciled ? "现金流水守恒已核对" : "现金流水待核"}${missingCount > 0 ? ` · 缺 ${missingCount} 只持仓收盘价` : ""} · 成交 ${cockpit.trade_count} 笔`,
		};
	}
	const wf = cockpit.alpha_waterfall;
	if (wf && cockpit.comparability?.is_comparable) {
		const diffManualPaper = wf.manual_return - wf.paper_return;
		const diffPp = diffManualPaper * 100;
		const mainLeg = [...wf.legs].sort((a, b) => Math.abs(b.delta_return) - Math.abs(a.delta_return))[0];
		const title =
			Math.abs(diffPp) <= 0.005
				? "实盘与模拟持平 0.00 pp"
				: diffPp > 0
					? `实盘跑赢模拟 ${fmtReviewSignedPp(diffManualPaper)}`
					: `实盘跑输模拟 ${fmtReviewSignedPp(diffManualPaper)}`;
		return {
			title,
			subtitle: mainLeg
				? `最大偏离来源：${mainLeg.label} (${fmtReviewSignedPp(mainLeg.delta_return)}) · 扣费后净损益 ${fmtReviewSignedMoney(pnl)} 元${!dailyComplete ? " · 缺日待核" : ""}`
				: `周期扣费后净损益 ${fmtReviewSignedMoney(pnl)} 元 · 成交 ${cockpit.trade_count} 笔${!dailyComplete ? " · 缺日待核" : ""}`,
		};
	}
	return {
		title:
			pnl > 0
				? `周期净盈利 ${fmtReviewSignedMoney(pnl)} 元`
				: pnl < 0
					? `周期净亏损 ${fmtReviewSignedMoney(pnl)} 元`
					: "周期盈亏持平 0.00 元",
		subtitle: `${ci.cash_reconciled ? "现金流水已核对守恒" : "资金恒等式待核"}${!dailyComplete ? " · 逐日 TWR 缺日待核" : ""} · 成交 ${cockpit.trade_count} 笔（有效 1R 样本 ${cockpit.r_sample_count} 笔）`,
	};
}

export const reviewLedgerBasis = "按交易日复盘，包含事后补录与更正（最新账本修订）";

export function buildReviewMarkdown(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly cockpit: ReviewCockpitResponse;
	readonly tagRows: readonly TagExpectancyRowResponse[];
}): string {
	const { accountId, startDate, endDate, cockpit, tagRows } = params;
	const ci = cockpit.cash_identity;
	const wf = cockpit.alpha_waterfall;
	const valuationComplete = (ci.opening_valuation_complete ?? true) && (ci.ending_valuation_complete ?? true);
	const dailyComplete = ci.daily_valuation_complete ?? true;
	const cashLine = valuationComplete
		? `- 资金恒等式：期初 ${fmtReviewMoney(ci.opening_equity)} + 净入金 ${fmtReviewSignedMoney(ci.net_external_inflow)} + 扣费后损益 ${fmtReviewSignedMoney(ci.net_pnl_after_fees)} = 期末 ${fmtReviewMoney(ci.ending_equity)}（总变化 ${fmtReviewSignedMoney(ci.total_change)} 元）`
		: `- 估值与现金核对：端点持仓缺价，周期损益与净值恒等式待核（缺价标的：${(ci.missing_quote_instruments ?? []).join(", ") || "见持仓"}）；现金流水守恒：${ci.cash_reconciled ? "已核对一致" : "待核"}`;
	const lines = [
		`# Ditto 深度复盘备忘录（${accountId} · ${startDate} ~ ${endDate}）`,
		"",
		`- ${reviewLedgerBasis} · 账户 \`${accountId}\`（${cockpit.account_kind}），复盘区间 \`${startDate}\` 至 \`${endDate}\``,
		cashLine,
		...(!dailyComplete ? ["- 逐日 TWR 状态：缺日待核（区间内存在未估值交易日，请补齐行情后复算）"] : []),
		wf
			? `- 四腿执行 Alpha：Model ${(wf.model_return * 100).toFixed(2)}% 至 Paper ${(wf.paper_return * 100).toFixed(2)}% 至 Manual ${(wf.manual_return * 100).toFixed(2)}%（摩擦 ${fmtReviewSignedPp(wf.delta_friction)} / 择时 ${fmtReviewSignedPp(wf.delta_timing)} / 否决 ${fmtReviewSignedPp(wf.delta_veto)} / 覆盖与离场 ${fmtReviewSignedPp(wf.delta_override_exit)} / 未解释残差 ${fmtReviewSignedPp(wf.delta_unexplained_residual)}）`
			: "- 执行 Alpha 瀑布：当前缺少独立 Paper 对照或策略信号基线，未满足三轨可比条件",
		reviewBenchmark(cockpit.brinson).markdown,
		"",
		"## PA / ICT / 威科夫标签 1R 期望矩阵",
		"| 标签 | 笔数 | 胜率 | 1R样本 | 期望R | 平均MAE(R) | 平均MFE(R) |",
		"|---|---:|---:|---:|---:|---:|---:|",
		...tagRows.map(
			(r) =>
				`| ${r.tag} | ${r.trade_count} | ${(r.win_rate * 100).toFixed(1)}% | ${r.r_sample_count} | ${r.expectancy_r !== null ? r.expectancy_r.toFixed(2) : "—"} | ${r.avg_mae_r !== null ? r.avg_mae_r.toFixed(2) : "—"} | ${r.avg_mfe_r !== null ? r.avg_mfe_r.toFixed(2) : "—"} |`,
		),
	];
	return lines.join("\n");
}

export function buildTradesCsv(
	accountId: string,
	startDate: string,
	endDate: string,
	trades: readonly TradeReplayMetricsResponse[],
): string {
	const header = [
		`# LEDGER=latest_available,ACCOUNT=${accountId},PERIOD=${startDate}..${endDate}`,
		"trade_id,ticker,name,entry_date,exit_date,entry_price,exit_price,quantity,net_pnl,return_rate,mtm_valuation_complete,mtm_quote_date,mae_rate,mfe_rate,risk_1r,realized_r,tags",
	];
	const rows = trades.map((t) =>
		[
			t.trade_id,
			t.ticker,
			`"${t.name.replaceAll('"', '""')}"`,
			t.entry_date,
			t.exit_date ?? "",
			t.entry_price,
			t.exit_price ?? "",
			t.quantity,
			t.net_pnl !== null ? t.net_pnl.toFixed(2) : "PENDING_QUOTE",
			t.return_rate !== null ? t.return_rate.toFixed(4) : "PENDING_QUOTE",
			t.mtm_valuation_complete ? "true" : "false",
			t.mtm_quote_date ?? "",
			t.mae_rate !== null ? t.mae_rate.toFixed(4) : "",
			t.mfe_rate !== null ? t.mfe_rate.toFixed(4) : "",
			t.risk_1r ?? "",
			t.realized_r ?? "",
			`"${t.tags.join(";")}"`,
		].join(","),
	);
	return [...header, ...rows].join("\n");
}
