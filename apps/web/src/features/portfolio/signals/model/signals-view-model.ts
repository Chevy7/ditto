import type { SignalPlanDetailResponse, SignalQueueRow } from "@/entities/account";
import { QuantDecimal, simulatePreTrade1R } from "@/lib/quant-decimal";
import type { PreOpenCheckItemResponse } from "../../api/signals";

export type SignalsViewMode = "browse" | "verify" | "batch";

export const SIGNALS_MODE_OPTIONS: readonly {
	readonly value: SignalsViewMode;
	readonly label: string;
	readonly testId: string;
}[] = [
	{ value: "browse", label: "浏览", testId: "signals-mode-browse" },
	{ value: "verify", label: "核对", testId: "signals-mode-verify" },
	{ value: "batch", label: "批量", testId: "signals-mode-batch" },
];

export const DEFAULT_1R_CAPITAL = 250_000;
export const DEFAULT_1R_RISK_PCT = 1.0;
export const DEFAULT_1R_STOP_RATIO = 0.92;
export const DEFAULT_1R_TARGET_RATIO = 1.18;

export function wholeVetoBlock(plan: SignalPlanDetailResponse | null): string | null {
	if (plan?.confirmed_pending) return "已有待登记成交腿，禁止整笔否决";
	if ((plan?.progress.booked_shares ?? 0) > 0) return "已有登记成交，只能停止执行余量";
	return null;
}

export const VETO_REASONS: readonly [
	{ readonly code: string; readonly label: string },
	...{ readonly code: string; readonly label: string }[],
] = [
	{ code: "ICT_LiquiditySweep", label: "ICT 流动性猎杀 / 假突破" },
	{ code: "ICT_FVG_Unfilled", label: "ICT FVG 未回补，盈亏比不足" },
	{ code: "Wyckoff_UTAD", label: "威科夫派发 / UTAD 顶部结构" },
	{ code: "PA_Resistance_Rejection", label: "PA 关键阻力位受阻" },
	{ code: "Discipline_ChaseHigh", label: "违纪规避：短线偏离过大不追高" },
	{ code: "Minefield_Event", label: "排雷规避：解禁/减持/公告风险" },
];

export const PRESET_TRADE_TAGS = [
	"ICT_FVG",
	"ICT_LiquiditySweep",
	"Wyckoff_Spring",
	"Wyckoff_UTAD",
	"PA_BOS_Retest",
	"违纪_追高",
] as const;

export interface SignalPlanParams {
	readonly entry: string;
	readonly stop: string;
	readonly target: string;
}

export interface ManualFillDraft {
	readonly draftKey: string;
	readonly accountId: string;
	readonly accountName: string;
	readonly signalDate: string;
	readonly row: SignalQueueRow;
	readonly side: "buy" | "sell";
	readonly idempotencyKey: string;
	readonly plannedQuantity: number;
	readonly plannedEntrySnapshot: number;
	readonly plannedRisk1rSnapshot: number | null;
	readonly quantity: string;
	readonly price: string;
	readonly fees: string;
	readonly tradeDate: string;
	readonly executedAt: string;
	readonly plannedEntry: string;
	readonly plannedStop: string;
	readonly plannedTarget: string;
	readonly risk1r: string;
	readonly tags: readonly string[];
	readonly note: string;
}

export interface VetoDraft {
	readonly planId: string | null;
	readonly planVersion: number | null;
	readonly generation: number | null;
	readonly accountId: string;
	readonly signalDate: string;
	readonly row: SignalQueueRow;
	readonly reasonCode: string;
	readonly tags: readonly string[];
	readonly note: string;
}

export interface SignalFeedback {
	readonly source?: "precheck" | "sizing";
	readonly kind: "ok" | "error";
	readonly text: string;
}

export function mintFillIdempotencyKey(signalId: string): string {
	return `signal-fill:${signalId}:${crypto.randomUUID()}`;
}

export function resolveSignalSide(row: {
	readonly direction?: string | null;
	readonly weight_delta_vs_manual?: number | null;
}): "buy" | "sell" {
	if (row.direction === "sell") return "sell";
	if (row.direction === "buy") return "buy";
	return (row.weight_delta_vs_manual ?? 0) < 0 ? "sell" : "buy";
}

export function fmtSignalWeightPoints(fraction: number): string {
	const val = fraction * 100;
	return `${val > 0 ? "+" : val < 0 ? "−" : ""}${Math.abs(val).toFixed(1)}`;
}

export function defaultPlanForSignal(row: SignalQueueRow): SignalPlanParams {
	const refPrice = row.reference_price;
	if (!Number.isFinite(refPrice) || refPrice <= 0) return { entry: "", stop: "", target: "" };
	return {
		entry: String(refPrice),
		stop: String(Number((refPrice * DEFAULT_1R_STOP_RATIO).toFixed(2))),
		target: String(Number((refPrice * DEFAULT_1R_TARGET_RATIO).toFixed(2))),
	};
}

export function makeFillDraftKey(
	accountId: string,
	signalDate: string,
	instrumentId: number,
	signalId: string,
): string {
	return `${accountId}|${signalDate}|${instrumentId}|${signalId}`;
}

export function isMorningAuctionWindow(now = new Date()): boolean {
	// Convert to Asia/Shanghai HH:MM
	const parts = new Intl.DateTimeFormat("en-GB", {
		timeZone: "Asia/Shanghai",
		hour: "2-digit",
		minute: "2-digit",
		hour12: false,
	}).formatToParts(now);
	const hour = Number(parts.find((p) => p.type === "hour")?.value ?? "0");
	const minute = Number(parts.find((p) => p.type === "minute")?.value ?? "0");
	const mins = hour * 60 + minute;
	return mins >= 9 * 60 + 15 && mins <= 9 * 60 + 29;
}

export function isAuctionAnomaly(row: SignalQueueRow, precheck?: PreOpenCheckItemResponse): boolean {
	if (row.is_one_word_limit || row.is_suspended || row.has_recent_unlock_30d) return true;
	if (!precheck) return false;
	return (
		precheck.verdict !== "executable" ||
		precheck.is_one_word_limit ||
		precheck.is_suspended ||
		precheck.is_limit_up_blocked ||
		precheck.is_limit_down_blocked ||
		precheck.has_near_up_limit_warning ||
		precheck.has_etf_nav_premium_warning ||
		precheck.has_gap_below_stop_loss_warning ||
		(precheck.overnight_minefields?.length ?? 0) > 0 ||
		(precheck.gap_atr != null && Math.abs(precheck.gap_atr) >= 1.0)
	);
}

export interface OrderProposal {
	readonly planId: string;
	readonly version: number;
	readonly shares: number;
	readonly stop: string | null;
}

export interface PlanComparisonRow {
	readonly label: string;
	readonly original: string;
	readonly sameQty: string;
	readonly currentTrial: string;
	readonly vsOriginal: string;
	readonly thisAdjustment: string;
}

/**
 * Exact BigInt fixed-point 5-column comparison matrix for the verification sheet:
 * 原计划 | 同价原量 | 当前试算 | 较原计划 | 本次调整
 */
interface ShrinkSuggestion {
	readonly shares: number;
	readonly ceiling: number;
}

export function buildPlanComparisonMatrix(params: {
	readonly lot?: { readonly minBuyQty: number; readonly buyStepQty: number };
	readonly plannedShares: number;
	readonly draftShares: number;
	readonly planPrice: number;
	readonly draftPrice: number;
	readonly stopPrice: number | null;
	readonly originalStop?: number | null;
	readonly totalEquity: number;
	readonly instrumentCode: string;
	readonly side: "buy" | "sell";
}): {
	readonly rows: readonly PlanComparisonRow[];
	readonly shrink: ShrinkSuggestion | null;
} {
	const { plannedShares, draftShares, planPrice, draftPrice, stopPrice, totalEquity, instrumentCode, side } = params;
	const origPriceD = QuantDecimal.from(Math.max(0, planPrice));
	const currPriceD = QuantDecimal.from(Math.max(0, draftPrice));
	const stopD = stopPrice !== null && stopPrice > 0 ? QuantDecimal.from(stopPrice) : null;

	const origNotional = origPriceD.mul(plannedShares).toNumber();
	const sameQtyNotional = currPriceD.mul(plannedShares).toNumber();
	const currNotional = currPriceD.mul(draftShares).toNumber();

	const originalStop = params.originalStop === undefined ? stopPrice : params.originalStop;
	const originalStopD = originalStop != null && originalStop > 0 ? QuantDecimal.from(originalStop) : null;
	const origRisk = originalStopD ? origPriceD.sub(originalStopD).abs().mul(plannedShares).toNumber() : 0;
	const sameQtyRisk = stopD ? currPriceD.sub(stopD).abs().mul(plannedShares).toNumber() : 0;
	const currRisk = stopD ? currPriceD.sub(stopD).abs().mul(draftShares).toNumber() : 0;

	const fmtYuan = (n: number) =>
		`¥${new Intl.NumberFormat("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 }).format(Math.round(n))}`;
	const fmtDeltaYuan = (n: number) =>
		`${n > 0 ? "+" : n < 0 ? "−" : ""}¥${new Intl.NumberFormat("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 0 }).format(Math.round(Math.abs(n)))}`;
	const fmtPct4 = (risk: number) => (totalEquity > 0 ? `${((risk / totalEquity) * 100).toFixed(4)}%` : "—");

	const sharesDelta = draftShares - plannedShares;
	let shrink: ShrinkSuggestion | null = null;
	if (
		side === "buy" &&
		instrumentCode &&
		stopPrice !== null &&
		stopPrice > 0 &&
		draftPrice > stopPrice &&
		totalEquity > 0
	) {
		const sim = simulatePreTrade1R({
			entryPrice: draftPrice,
			stopPrice,
			shares: draftShares,
			navCny: totalEquity,
			maxRiskRatio: 0.01,
			...(params.lot && { lotSize: params.lot.minBuyQty, buyStepQty: params.lot.buyStepQty }),
			instrumentCode,
		});
		if (sim.isOverBudget && sim.maxAllowedShares < draftShares) {
			shrink = { shares: sim.maxAllowedShares, ceiling: sim.budgetCny.div(sim.riskPerShare).toNumber() };
		}
	}

	const rows: PlanComparisonRow[] = [
		{
			label: "股数",
			original: `${plannedShares}`,
			sameQty: `${plannedShares}`,
			currentTrial: `${draftShares}`,
			vsOriginal: sharesDelta === 0 ? "0" : `${sharesDelta > 0 ? "+" : "−"}${Math.abs(sharesDelta)}`,
			thisAdjustment: sharesDelta === 0 ? "不变" : `${sharesDelta > 0 ? "增" : "缩"} ${Math.abs(sharesDelta)}`,
		},
		{
			label: "金额",
			original: fmtYuan(origNotional),
			sameQty: fmtYuan(sameQtyNotional),
			currentTrial: fmtYuan(currNotional),
			vsOriginal: fmtDeltaYuan(currNotional - origNotional),
			thisAdjustment: fmtDeltaYuan(currNotional - sameQtyNotional),
		},
		{
			label: "单笔 1R",
			original: originalStopD ? `${fmtYuan(origRisk)} (${fmtPct4(origRisk)})` : "—",
			sameQty: stopD ? `${fmtYuan(sameQtyRisk)} (${fmtPct4(sameQtyRisk)})` : "—",
			currentTrial: stopD ? `${fmtYuan(currRisk)} (${fmtPct4(currRisk)})` : "—",
			vsOriginal: originalStopD && stopD ? fmtDeltaYuan(currRisk - origRisk) : "—",
			thisAdjustment: stopD ? fmtDeltaYuan(currRisk - sameQtyRisk) : "—",
		},
	];

	return { rows, shrink };
}
