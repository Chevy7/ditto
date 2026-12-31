import { yieldEvidence } from "@/entities/query-clock";
import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { MarketContext } from "../api/market-evidence";
import type { ETFRotationResponse, IndustryHeatmapResponse, MacroQuadrantsResponse } from "../api/markets";

type ErpBand = MacroQuadrantsResponse["q1_erp_bands"];

// The fallback can affect ERP only when the daily curve has no visible point.
// Treat an absent or malformed observation as a dependency, even on re-entry.
export function observesMacroDataset(dataset: string, evidence: unknown) {
	return dataset !== "macro_cn_indicator_vintages" || !hasDailyYield(evidence);
}
function hasDailyYield(data: unknown): boolean {
	if (typeof data !== "object" || !data || !("q1_erp_bands" in data)) return false;
	const band = data.q1_erp_bands;
	if (typeof band !== "object" || !band || !("cn_yield" in band)) return false;
	const evidence = band.cn_yield;
	return (
		typeof evidence === "object" &&
		evidence !== null &&
		"source" in evidence &&
		evidence.source === "rate_cn_yield_daily" &&
		"observation_count" in evidence &&
		typeof evidence.observation_count === "number" &&
		Number.isSafeInteger(evidence.observation_count) &&
		evidence.observation_count > 0
	);
}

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
	readonly macro: Pick<MacroQuadrantsResponse, "lake_generation_id" | "q1_erp_bands"> | undefined;
	readonly industry: IndustryHeatmapResponse | undefined;
	readonly etf: ETFRotationResponse | undefined;
}

export function marketObservations({ context, macro, industry, etf }: ObservationsProps) {
	const band = macro?.q1_erp_bands;
	const groups = etf?.groups;
	const universe = etf?.raw_candidate_count ?? groups?.reduce((total, group) => total + group.count, 0);
	const targetDate = etf?.target_date ?? etf?.trade_date ?? "待核";
	const quoted = etf?.target_date_eligible_count ?? etf?.current_quote_count;
	const ranked = etf?.ranked_count;
	const etfLine =
		ranked != null && etf?.raw_candidate_count != null
			? `ETF 目标日 ${targetDate} · 原集合 ${universe ?? "—"} → 品种有效 ${etf.category_eligible_count} → 当日有效 ${quoted ?? "—"} → 入榜 ${ranked} · 读取代际 ${etf?.lake_generation_id ?? "待核"}`
			: `ETF ${targetDate} · 当日报价 ${quoted ?? "—"}/${universe ?? "—"} 只 · 读取代际 ${etf?.lake_generation_id ?? "待核"}`;
	return {
		industry: `申万一级 ${industry?.trade_date ?? "待核"} · 有效 ${industry?.effective_formal_count ?? "—"}/${industry?.expected_formal_count ?? "—"} · 读取代际 ${industry?.lake_generation_id ?? "待核"}`,
		etf: etfLine,
		samples: `ERP · 有效样本 ${band?.effective_obs_count ?? "—"}/${band?.calendar_obs_count ?? "—"} · 读取代际 ${macro?.lake_generation_id ?? "待核"}`,
		yieldDetail: band ? erpObservations(band).detail : null,
		metrics: (context?.metrics ?? []).map((metric) => ({
			key: metric.name,
			detail: `${metricTitle(metric.name)} · ${metric.observed_on ?? "日期待核"} · ${metric.observation_count?.toLocaleString("zh-CN") ?? "—"} ${metric.name === "a_share_breadth" ? "只" : "个观测"}`,
			reference: metric.evidence_ref,
		})),
	};
}
export function buildVerdict(
	context: MarketContext | undefined,
	tradeDate: string | null | undefined,
	advancing: number | null,
	total: number,
) {
	const day = tradeDate?.slice(5, 10) ?? "日期待核";
	const headline =
		total > 0 && advancing != null ? `申万一级 · ${day} · ${advancing}/${total} 行业上涨` : "申万一级行情待补齐";
	const label = context?.status === "blocked" ? "输入不全，暂停判断" : regimeLabel(assessedRegime(context));
	const summary = `跨资产环境 · ${sessionDateTime(context?.as_of ?? "")?.slice(5, 10) ?? "日期待核"} · ${label}${context?.status === "degraded" ? "（降级）" : ""}`;
	return { headline, summary };
}

export function overviewEtfs(data: ETFRotationResponse | undefined) {
	const targetDate = data?.target_date ?? data?.trade_date ?? null;
	const items = (data?.groups ?? [])
		.flatMap((group) => group.items ?? [])
		.filter(
			(item) =>
				Boolean(targetDate) &&
				item.trade_date === targetDate &&
				item.close != null &&
				Number.isFinite(item.close) &&
				item.close > 0,
		)
		.sort((a, b) => (b.return_20d ?? Number.NEGATIVE_INFINITY) - (a.return_20d ?? Number.NEGATIVE_INFINITY))
		.slice(0, 6);
	const first = items[0];
	const leader = Number.isFinite(first?.return_20d) ? first : null;
	return { items, leader, tied: leader != null && leader.return_20d === items[1]?.return_20d };
}
