export interface HolderTradeEventShape {
	readonly ann_date: string;
	readonly holder_name: string;
	readonly in_de: string;
	readonly begin_date?: string | null | undefined;
	readonly close_date?: string | null | undefined;
	readonly trade_stage?: string | null | undefined;
}

export function formatHolderTradeStageLabel(ev: Pick<HolderTradeEventShape, "in_de" | "trade_stage">): string {
	const stage = ev.trade_stage ?? "actual";
	const rawDir = ev.in_de.trim().toLowerCase();
	const dirLabel =
		rawDir === "de" || rawDir === "decrease" ? "减持" : rawDir === "in" || rawDir === "increase" ? "增持" : ev.in_de;
	if (stage === "plan") {
		return `${dirLabel}计划`;
	}
	if (stage === "plan_summary") {
		return `${dirLabel}汇总`;
	}
	return `实际${dirLabel}`;
}

export function formatHolderTradeInterval(ev: Pick<HolderTradeEventShape, "begin_date" | "close_date">): string | null {
	if (!ev.close_date) {
		return null;
	}
	return ev.begin_date ? `${ev.begin_date}~${ev.close_date}` : `截至 ${ev.close_date}`;
}

export function holderTradeEventKey(ev: HolderTradeEventShape): string {
	const stage = ev.trade_stage ?? "actual";
	return `${ev.ann_date}:${ev.holder_name}:${ev.in_de}:${ev.begin_date ?? "na"}:${ev.close_date ?? "na"}:${stage}`;
}
