import { resolveChartTheme } from "@/components/chart/cockpit/chart-theme";
import type {
	ReviewCockpitResponse,
	TagExpectancyRowResponse,
	TradeReplayMetricsResponse,
} from "../api/review-cockpit";
import { triggerBlobDownload } from "../lib/download";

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
	paper_account_id: "独立 Paper 模拟账户",
	paper_account_missing: "独立 Paper 模拟账户",
	strategy_id: "对照 Model 策略基线",
	model_strategy_missing: "对照 Model 策略基线",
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

export function fmtReviewMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: 2 }).format(val);
}

export function fmtReviewSignedMoney(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${fmtReviewMoney(Math.abs(val))}`;
}

export function fmtReviewSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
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
	const pnl = cockpit.cash_identity.net_pnl_after_fees;
	const wf = cockpit.alpha_waterfall;
	if (wf && cockpit.comparability?.is_comparable) {
		const diffManualPaper = wf.manual_return - wf.paper_return;
		const mainLeg = [...wf.legs].sort((a, b) => Math.abs(b.delta_return) - Math.abs(a.delta_return))[0];
		return {
			title:
				diffManualPaper >= 0
					? `实盘跑赢模拟 ${fmtReviewSignedPct(diffManualPaper)}`
					: `实盘较模拟回撤 ${fmtReviewSignedPct(diffManualPaper)}`,
			subtitle: mainLeg
				? `最大偏离来源：${mainLeg.label} (${fmtReviewSignedPct(mainLeg.delta_return)}) · 扣费后净损益 ${fmtReviewSignedMoney(pnl)} 元`
				: `周期扣费后净损益 ${fmtReviewSignedMoney(pnl)} 元 · 成交 ${cockpit.trade_count} 笔`,
		};
	}
	return {
		title:
			pnl > 0
				? `周期净盈利 ${fmtReviewSignedMoney(pnl)} 元`
				: pnl < 0
					? `周期净回撤 ${fmtReviewSignedMoney(pnl)} 元`
					: "深度复盘与执行归因",
		subtitle: `资金恒等式已闭环 · 成交 ${cockpit.trade_count} 笔（有效 1R 样本 ${cockpit.r_sample_count} 笔）`,
	};
}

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
	const br = cockpit.brinson;
	const lines = [
		`# Ditto 深度复盘备忘录（${accountId} · ${startDate} ~ ${endDate}）`,
		"",
		`- PIT 口径：账户 \`${accountId}\`（${cockpit.account_kind}），复盘区间 \`${startDate}\` 至 \`${endDate}\``,
		`- 资金恒等式：期初 ${fmtReviewMoney(ci.opening_equity)} + 净入金 ${fmtReviewSignedMoney(ci.net_external_inflow)} + 扣费后损益 ${fmtReviewSignedMoney(ci.net_pnl_after_fees)} = 期末 ${fmtReviewMoney(ci.ending_equity)}（总变化 ${fmtReviewSignedMoney(ci.total_change)} 元）`,
		wf
			? `- 四腿执行 Alpha：Model ${(wf.model_return * 100).toFixed(2)}% 至 Paper ${(wf.paper_return * 100).toFixed(2)}% 至 Manual ${(wf.manual_return * 100).toFixed(2)}%（摩擦 ${(wf.delta_friction * 100).toFixed(2)}% / 择时 ${(wf.delta_timing * 100).toFixed(2)}% / 否决 ${(wf.delta_veto * 100).toFixed(2)}% / 覆盖与离场 ${(wf.delta_override_exit * 100).toFixed(2)}%）`
			: "- 执行 Alpha 瀑布：当前缺少独立 Paper 对照或策略信号基线，未满足三轨可比条件",
		`- Brinson 归因：超额 ${(br.excess_return * 100).toFixed(2)}% = 配置 ${(br.total_allocation * 100).toFixed(2)}% + 选股 ${(br.total_selection * 100).toFixed(2)}% + 交互 ${(br.total_interaction * 100).toFixed(2)}%`,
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
		`# PIT_ACCOUNT=${accountId},PERIOD=${startDate}..${endDate}`,
		"trade_id,ticker,name,entry_date,exit_date,entry_price,exit_price,quantity,net_pnl,return_rate,mae_rate,mfe_rate,risk_1r,realized_r,tags",
	];
	const rows = trades.map((t) =>
		[
			t.trade_id,
			t.ticker,
			`"${t.name.replaceAll('"', '""')}"`,
			t.entry_date,
			t.exit_date ?? "",
			t.entry_price,
			t.exit_price,
			t.quantity,
			t.net_pnl.toFixed(2),
			t.return_rate.toFixed(4),
			t.mae_rate.toFixed(4),
			t.mfe_rate.toFixed(4),
			t.risk_1r ?? "",
			t.realized_r ?? "",
			`"${t.tags.join(";")}"`,
		].join(","),
	);
	return [...header, ...rows].join("\n");
}

export function exportReviewSummaryPng(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly cockpit: ReviewCockpitResponse;
}): void {
	const canvas = document.createElement("canvas");
	canvas.width = 960;
	canvas.height = 420;
	const ctx = canvas.getContext("2d");
	if (!ctx) return;
	const theme = resolveChartTheme();
	const styles = window.getComputedStyle(document.documentElement);
	const bg = styles.getPropertyValue("--surface-app").trim() || theme.background;
	const fg = styles.getPropertyValue("--text-primary").trim() || theme.axisText;
	const sub = styles.getPropertyValue("--text-secondary").trim() || theme.neutral;
	ctx.fillStyle = bg;
	ctx.fillRect(0, 0, canvas.width, canvas.height);
	ctx.fillStyle = fg;
	ctx.font = "600 22px sans-serif";
	ctx.fillText(`Ditto 复盘摘要 · ${params.accountId} (${params.startDate} ~ ${params.endDate})`, 32, 48);
	const ci = params.cockpit.cash_identity;
	const wf = params.cockpit.alpha_waterfall;
	ctx.font = "500 18px monospace";
	ctx.fillText(
		`总资产变化: ${fmtReviewSignedMoney(ci.total_change)} 元  |  净入金: ${fmtReviewSignedMoney(ci.net_external_inflow)} 元  |  扣费后损益: ${fmtReviewSignedMoney(ci.net_pnl_after_fees)} 元`,
		32,
		104,
	);
	ctx.fillText(
		`期初 ${fmtReviewMoney(ci.opening_equity)} + 净入金 ${fmtReviewSignedMoney(ci.net_external_inflow)} + 损益 ${fmtReviewSignedMoney(ci.net_pnl_after_fees)} = 期末 ${fmtReviewMoney(ci.ending_equity)}`,
		32,
		142,
	);
	ctx.fillText(
		wf
			? `Model ${(wf.model_return * 100).toFixed(2)}% -> Paper ${(wf.paper_return * 100).toFixed(2)}% -> Manual ${(wf.manual_return * 100).toFixed(2)}%`
			: "Model / Paper / Manual: 未满足三轨可比条件",
		32,
		194,
	);
	ctx.fillStyle = sub;
	ctx.font = "400 14px monospace";
	ctx.fillText(
		`PIT 口径: 账户 ${params.accountId} | 区间 ${params.startDate}..${params.endDate} | 交易 ${params.cockpit.trade_count} 笔 | 1R样本 ${params.cockpit.r_sample_count} 笔`,
		32,
		376,
	);
	canvas.toBlob((blob) => {
		if (blob) triggerBlobDownload(`ditto-review-${params.accountId}-${params.startDate}-${params.endDate}.png`, blob);
	}, "image/png");
}
