import type { CollisionPriceLabelSpec, OffsetBracketSpec, ReferenceLineSpec } from "@/components/chart";
import type { BarPeriod, CockpitBar } from "@/components/chart/cockpit/chart-data";
import type { SignalPlanDetailResponse } from "@/entities/account";
import { INTRADAY_LABEL_PRIORITY } from "@/entities/instrument";
import { formatLevelPrice } from "@/lib/format-market";
import type { InstrumentDualContextResponse } from "../api/dual-context";
import { tradeDateToUnix } from "./chart-mapping";

export function tradeLevelAction(side: "sell" | "buy" | undefined) {
	return side === "sell" ? "卖出" : "入场";
}

export type ChartObjectMode = "tomorrow_candidate" | "today_plan";

/**
 * 缺失会话补 whitespace 点：chart engine 只对 `close === null` 的 bar 渲染断口。
 * 日频按天补点；周/月频只在整桶无 bar 时补一个点，桶内缺口由服务端 `partial` 表达。
 */
export function buildDisplayBarsWithMissingSessions(
	bars: readonly CockpitBar[],
	period: BarPeriod,
	missingSessions: readonly string[],
	missingAdjustmentSessions: readonly string[] = [],
): readonly CockpitBar[] {
	const missing = [...missingSessions, ...missingAdjustmentSessions];
	if (missing.length === 0) return bars;
	if (period === "daily") {
		const present = new Set(bars.map((bar) => bar.time));
		const holes: CockpitBar[] = missing
			.filter((day) => !present.has(tradeDateToUnix(day)))
			.map((day) => ({ time: tradeDateToUnix(day), close: null, volume: null }));
		return [...bars, ...holes].sort((left, right) => left.time - right.time);
	}
	const bucketOf = (unix: number): string => {
		const date = new Date(unix * 1000);
		if (period === "weekly") {
			const monday = new Date(date);
			monday.setUTCDate(monday.getUTCDate() - ((monday.getUTCDay() + 6) % 7));
			return `w${monday.getUTCFullYear()}-${monday.getUTCMonth() + 1}-${monday.getUTCDate()}`;
		}
		return `m${date.getUTCFullYear()}-${date.getUTCMonth() + 1}`;
	};
	const populated = new Set(bars.map((bar) => bucketOf(bar.time)));
	const emptyBuckets = new Map<string, number>();
	for (const day of missing) {
		const time = tradeDateToUnix(day);
		const bucket = bucketOf(time);
		if (populated.has(bucket)) continue;
		const current = emptyBuckets.get(bucket);
		if (current === undefined || time > current) emptyBuckets.set(bucket, time);
	}
	const holes: CockpitBar[] = [...emptyBuckets.values()].map((time) => ({
		time,
		close: null,
		volume: null,
	}));
	return [...bars, ...holes].sort((left, right) => left.time - right.time);
}

/**
 * 构造双对象（今日计划 / 明日候选）的水平参考线与右侧防碰撞价签。
 * 仅更新此返回对象可触发 ChartCockpit 轻量原语刷新，避免销毁主系列或重置缩放窗口。
 */
export function buildDualObjectChartOverlays(
	activeObjectMode: ChartObjectMode,
	syncedPlan: SignalPlanDetailResponse | undefined,
	dualContext: InstrumentDualContextResponse | null,
	presentation: { readonly digits: number; readonly entry: number | null; readonly stop: number | null },
): {
	readonly referenceLines: readonly ReferenceLineSpec[];
	readonly priceLabels: readonly CollisionPriceLabelSpec[];
} {
	const { digits } = presentation;
	const refs: ReferenceLineSpec[] = [];
	const labels: CollisionPriceLabelSpec[] = [];
	if (activeObjectMode === "today_plan") {
		const action = tradeLevelAction(syncedPlan?.side ?? dualContext?.today_plan_object?.side);
		const planPrice = syncedPlan
			? Number(syncedPlan.plan_price)
			: dualContext?.today_plan_object
				? Number(dualContext.today_plan_object.plan_price)
				: null;
		const stopPrice =
			syncedPlan?.stop_price != null
				? Number(syncedPlan.stop_price)
				: dualContext?.today_plan_object?.stop_price != null
					? Number(dualContext.today_plan_object.stop_price)
					: null;
		const targetPrice =
			syncedPlan?.target_price != null
				? Number(syncedPlan.target_price)
				: dualContext?.today_plan_object?.target_price != null
					? Number(dualContext.today_plan_object.target_price)
					: null;
		if (planPrice !== null && Number.isFinite(planPrice) && planPrice > 0) {
			refs.push({
				id: "dual-plan-entry",
				label: `计划${action}`,
				price: planPrice,
				color: "var(--brand-accent)",
				lineStyle: "solid",
			});
			labels.push({
				id: "dual-lbl-entry",
				label: `计划${presentation.entry === planPrice ? "+试算" : ""}${action}`,
				price: planPrice,
				valueText: formatLevelPrice(planPrice, digits),
				color: "var(--brand-accent)",
				priority: INTRADAY_LABEL_PRIORITY.plan,
				solid: true,
			});
		}
		if (stopPrice !== null && Number.isFinite(stopPrice) && stopPrice > 0) {
			refs.push({
				id: "dual-plan-stop",
				label: "结构止损",
				price: stopPrice,
				color: "var(--market-down-fg)",
				lineStyle: "dashed",
			});
			labels.push({
				id: "dual-lbl-stop",
				label: presentation.stop === stopPrice ? "计划+试算止损" : "计划止损",
				price: stopPrice,
				valueText: formatLevelPrice(stopPrice, digits),
				color: "var(--market-down-fg)",
				priority: INTRADAY_LABEL_PRIORITY.stop,
			});
		}
		if (targetPrice !== null && Number.isFinite(targetPrice) && targetPrice > 0) {
			refs.push({
				id: "dual-plan-target",
				label: "计划目标",
				price: targetPrice,
				color: "var(--market-up-fg)",
				lineStyle: "dotted",
			});
			labels.push({
				id: "dual-lbl-target",
				label: "目标",
				price: targetPrice,
				valueText: formatLevelPrice(targetPrice, digits),
				color: "var(--market-up-fg)",
				priority: INTRADAY_LABEL_PRIORITY.note,
			});
		}
	} else if (dualContext?.candidate_object?.planned_entry) {
		const candPrice = dualContext.candidate_object.planned_entry;
		refs.push({
			id: "dual-cand-ref",
			label: "明日候选观察价",
			price: candPrice,
			color: "var(--chart-series-neutral)",
			lineStyle: "dashed",
		});
		labels.push({
			id: "dual-lbl-cand",
			label: "明日候选",
			price: candPrice,
			valueText: formatLevelPrice(candPrice, digits),
			color: "var(--chart-series-neutral)",
			priority: INTRADAY_LABEL_PRIORITY.note,
		});
	}
	return { referenceLines: refs, priceLabels: labels };
}

export function buildDualObjectOffsetBracket(input: {
	readonly activeObjectMode: ChartObjectMode;
	readonly syncedPlan: SignalPlanDetailResponse | undefined;
	readonly dualContext: InstrumentDualContextResponse | null;
	readonly activeMicroLastPrice: number | null | undefined;
	readonly fallbackClose: number | null | undefined;
}): OffsetBracketSpec | null {
	const { activeObjectMode, syncedPlan, dualContext, activeMicroLastPrice, fallbackClose } = input;
	const anchorPrice =
		activeObjectMode === "today_plan"
			? syncedPlan
				? Number(syncedPlan.plan_price)
				: dualContext?.today_plan_object
					? Number(dualContext.today_plan_object.plan_price)
					: null
			: (dualContext?.candidate_object?.planned_entry ?? null);
	const measurePrice =
		activeMicroLastPrice != null && Number.isFinite(activeMicroLastPrice) && activeMicroLastPrice > 0
			? activeMicroLastPrice
			: (fallbackClose ?? null);
	if (
		anchorPrice === null ||
		measurePrice === null ||
		!Number.isFinite(anchorPrice) ||
		!Number.isFinite(measurePrice) ||
		anchorPrice <= 0 ||
		measurePrice <= 0 ||
		Math.abs(measurePrice - anchorPrice) <= 1e-6
	) {
		return null;
	}
	const diffPct = ((measurePrice - anchorPrice) / anchorPrice) * 100;
	const sign = diffPct > 0 ? "+" : diffPct < 0 ? "−" : "";
	return {
		planPrice: anchorPrice,
		measurePrice,
		label: `偏离 ${sign}${Math.abs(diffPct).toFixed(2)}%`,
		color: "var(--status-warn-fg)",
		planColor: "var(--brand-accent)",
		kind: "live",
	};
}

export function computeChartLimitBand(
	rawBars: readonly { readonly close?: number | null }[] | undefined,
	ticker: string,
): { readonly prevClose: number; readonly limitRatio: number } | null {
	if (!rawBars || rawBars.length < 2) return null;
	const prevClose = rawBars.at(-2)?.close;
	if (typeof prevClose !== "number" || !Number.isFinite(prevClose) || prevClose <= 0) return null;
	const limitRatio = /^(300|301|688|689)/.test(ticker) ? 0.2 : /^(8|4|92)/.test(ticker) ? 0.3 : 0.1;
	return { prevClose, limitRatio };
}

export function buildManualDraftHref(input: {
	readonly numericInstrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly side?: string | null | undefined;
	readonly accountId?: string | undefined;
	readonly planPrice?: string | number | null | undefined;
	readonly stopPrice?: string | number | null | undefined;
	readonly targetPrice?: string | number | null | undefined;
	readonly quantity?: number | null | undefined;
}): string {
	const params = new URLSearchParams({
		tab: "manual",
		draft_instrument_id: String(input.numericInstrumentId),
		draft_ticker: input.ticker,
		draft_name: input.name,
		draft_side: input.side ?? "buy",
	});
	if (input.accountId) params.set("account_id", input.accountId);
	if (input.planPrice) params.set("draft_price", String(input.planPrice));
	if (input.stopPrice) params.set("draft_stop", String(input.stopPrice));
	if (input.targetPrice) params.set("draft_target", String(input.targetPrice));
	if (input.quantity) params.set("draft_quantity", String(input.quantity));
	return `/portfolio/accounts?${params.toString()}`;
}
