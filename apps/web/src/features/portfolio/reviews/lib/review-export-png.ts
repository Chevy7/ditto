import { resolveChartTheme } from "@/components/chart/cockpit/chart-theme";
import { triggerBlobDownload } from "../../accounts/lib/download";
import type { ReviewCockpitResponse } from "../../api/review-cockpit";
import { fmtReviewMoney, fmtReviewSignedMoney, reviewLedgerBasis } from "../model/review-view-model";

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
	const valuationComplete = (ci.opening_valuation_complete ?? true) && (ci.ending_valuation_complete ?? true);
	ctx.font = "500 18px monospace";
	if (!valuationComplete) {
		ctx.fillText(`端点持仓缺价 · 周期盈亏待核  |  现金流水守恒: ${ci.cash_reconciled ? "已核对" : "待核"}`, 32, 104);
		ctx.fillText(
			`缺价标的: ${(ci.missing_quote_instruments ?? []).join(", ") || "见持仓明细"}  |  净入金: ${fmtReviewSignedMoney(ci.net_external_inflow)} 元`,
			32,
			142,
		);
	} else {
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
	}
	ctx.fillText(
		wf
			? `Model ${(wf.model_return * 100).toFixed(2)}% -> Paper ${(wf.paper_return * 100).toFixed(2)}% -> Manual ${(wf.manual_return * 100).toFixed(2)}%`
			: "Model / Paper / Manual: 未满足三轨可比条件",
		32,
		194,
	);
	ctx.fillStyle = sub;
	ctx.font = "400 14px monospace";
	ctx.fillText(reviewLedgerBasis, 32, 348, 896);
	ctx.fillText(
		`账户 ${params.accountId} | 区间 ${params.startDate}..${params.endDate} | 交易 ${params.cockpit.trade_count} 笔 | 1R样本 ${params.cockpit.r_sample_count} 笔`,
		32,
		376,
		896,
	);
	canvas.toBlob((blob) => {
		if (blob) triggerBlobDownload(`ditto-review-${params.accountId}-${params.startDate}-${params.endDate}.png`, blob);
	}, "image/png");
}
