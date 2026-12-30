import { formatBarTimestamp } from "@/components/chart/cockpit/chart-data";
import type { IntradayBarsResponseModel } from "@/entities/instrument";
import { formatLevelPrice } from "@/lib/format-market";
import type { InstrumentChart } from "../api/instrument-workspace";

export const MINUTE_PRICE_NOTE = "分钟分界可能不同，量价仅供参考";

function adjustment(value: string | undefined) {
	return value === "none" ? "未复权" : value === "qfq" ? "前复权" : value === "hfq" ? "后复权" : "复权口径未知";
}

export function chartQuoteComparison(input: {
	readonly daily: InstrumentChart["bars"][number] | undefined;
	readonly dailyAdjustment: string | undefined;
	readonly sources: readonly string[] | undefined;
	readonly intraday: IntradayBarsResponseModel | undefined;
	readonly minutePeriod: string;
	readonly digits: number;
	readonly plan: { readonly plan_price: number | string; readonly basis_close_date?: string | null | undefined } | null;
	readonly minuteLabel: string;
	readonly dailyState: "loading" | "error" | "settled";
	readonly staleDaily: boolean;
	readonly minuteState: "loading" | "error" | "settled";
}) {
	const { daily, intraday, digits } = input;
	const day =
		input.dailyState === "loading"
			? "日线读取中"
			: input.dailyState === "error"
				? "日线读取失败"
				: daily
					? `日线 ${daily.trade_date.slice(5)} 收盘 ${daily.close.toFixed(digits)} · ${input.sources?.join("/") || "来源未知"} ${adjustment(input.dailyAdjustment)}${input.staleDaily ? " · 非最新" : ""}`
					: "日线缺失";
	const last = intraday?.bars?.at(-1);
	const end = last ? formatBarTimestamp(Date.parse(last.bar_end) / 1000, true) : "";
	const fetched =
		intraday && !last?.is_complete ? formatBarTimestamp(Date.parse(intraday.fetched_at) / 1000, true) : "";
	const minute =
		last && end && intraday
			? `${input.minuteLabel} · ${intraday.period} ${end} ${last.close.toFixed(digits)} · ${last.is_complete ? "已完柱" : "未完柱"}${fetched ? ` · 采集 ${fetched}` : ""} · ${intraday.source === "cache" ? "本地缓存" : intraday.source} ${adjustment(intraday.adjustment)} · ${MINUTE_PRICE_NOTE}`
			: `${input.minutePeriod} ${input.minuteState === "loading" ? "读取中" : input.minuteState === "error" ? "分钟读取失败" : "缺分钟数据"}`;
	const plan =
		input.plan != null
			? `计划用价 ${formatLevelPrice(Number(input.plan.plan_price), digits)} · 依据 ${input.plan.basis_close_date?.slice(5) ?? "待核"}`
			: "无计划用价";
	return `${day}　${minute}　${plan}`;
}
