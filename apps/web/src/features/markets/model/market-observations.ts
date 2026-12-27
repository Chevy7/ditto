import { yieldEvidence } from "@/entities/query-clock";
import type { MarketContext } from "../api/market-evidence";
import type { ETFRotationResponse, IndustryHeatmapResponse, MacroQuadrantsResponse } from "../api/markets";

type ErpBand = MacroQuadrantsResponse["q1_erp_bands"];

export function assessedRegime(context: MarketContext | undefined) {
	if (!context || context.status === "blocked") return null;
	if (
		context.regime_label === "balanced" &&
		(context.status !== "ready" ||
			context.missing_inputs?.length !== 0 ||
			!context.source_snapshot_ids?.length ||
			!Number.isFinite(context.regime_score))
	)
		return null;
	return context.regime_label;
}

export function regimeLabel(label?: MarketContext["regime_label"]): string {
	if (label === "risk_on") return "风险偏好";
	if (label === "risk_off") return "风险规避";
	if (label === "balanced") return "均衡";
	return "暂无结论";
}

export function erpObservations(q: ErpBand) {
	const source = yieldEvidence(q.cn_yield);
	const warning = !q.cn_yield ? " · 利率来源待核" : source.notice ? ` · ${source.label}源${source.notice}` : "";
	return {
		label: source.label,
		warning,
		detail: `估值日 ${q.latest_date ?? "待核"} · ${source.label} ${q.cn_yield_date ?? "观察日待核"} · ${source.publication}`,
	};
}

const metricLabels: Readonly<Record<string, string>> = {
	a_share_breadth: "A 股涨跌",
	benchmark_return_20d: "基准 20 日收益",
	realized_volatility_20d: "基准 20 日波动",
	small_cap_return_20d: "小盘 20 日收益",
	large_cap_return_20d: "大盘 20 日收益",
	macro_trend_score: "国内宏观趋势",
};

function metricTitle(name: string) {
	if (name.startsWith("global_index_"))
		return name
			.slice("global_index_".length)
			.replace(/_close$/, "")
			.toUpperCase();
	if (name.startsWith("fred_")) return name.toUpperCase().replace("FRED_", "FRED ");
	return metricLabels[name] ?? name;
}

interface ObservationsProps {
	readonly context: MarketContext | undefined;
	readonly macro: MacroQuadrantsResponse | undefined;
	readonly industry: IndustryHeatmapResponse | undefined;
	readonly etf: ETFRotationResponse | undefined;
}

export function marketObservations({ context, macro, industry, etf }: ObservationsProps) {
	const band = macro?.q1_erp_bands;
	const groups = etf?.groups;
	const universe = groups?.reduce((total, group) => total + group.count, 0);
	const quoted = etf?.current_quote_count;
	return {
		industry: `申万一级 ${industry?.trade_date ?? "待核"} · 有效 ${industry?.effective_formal_count ?? "—"}/${industry?.expected_formal_count ?? "—"} · 读取代际 ${industry?.lake_generation_id ?? "待核"}`,
		etf: `ETF ${etf?.trade_date ?? "待核"} · 当日报价 ${quoted ?? "—"}/${universe ?? "—"} 只 · 读取代际 ${etf?.lake_generation_id ?? "待核"}`,
		samples: `ERP · 有效样本 ${band?.effective_obs_count ?? "—"}/${band?.calendar_obs_count ?? "—"} · 读取代际 ${macro?.lake_generation_id ?? "待核"}`,
		yieldDetail: band ? erpObservations(band).detail : null,
		metrics: (context?.metrics ?? []).map((metric) => ({
			key: metric.name,
			detail: `${metricTitle(metric.name)} · ${metric.observed_on ?? "日期待核"} · ${metric.observation_count?.toLocaleString("zh-CN") ?? "—"} ${metric.name === "a_share_breadth" ? "只" : "个观测"}`,
			reference: metric.evidence_ref,
		})),
	};
}
