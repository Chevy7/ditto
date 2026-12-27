import type { MarketContext } from "../api/market-evidence";
import type { ETFRotationResponse, IndustryHeatmapResponse, MacroQuadrantsResponse } from "../api/markets";

type ErpBand = MacroQuadrantsResponse["q1_erp_bands"];

const sourceStatuses = {
	ready: "就绪",
	degraded: "降级",
	empty_suspect: "疑似缺数",
	failed: "失败",
	optional_skip: "已跳过",
	pending: "待更新",
} as const;

export function yieldSource(q: ErpBand) {
	if (q.cn_yield_source === "rate_cn_yield_daily") return "中债";
	if (q.cn_yield_source === "macro_cn_indicator_vintages") return "宏观利率";
	return "利率来源待核";
}

export function yieldWarning(q: ErpBand) {
	return q.cn_yield_status === "ready"
		? ""
		: !q.cn_yield_source || !q.cn_yield_status
			? " · 利率来源待核"
			: ` · ${yieldSource(q)}源${sourceStatuses[q.cn_yield_status]}`;
}

export function ErpObservations({ band: q }: { readonly band: ErpBand }) {
	return (
		<p className="text-xs text-(--text-secondary)">
			估值日 {q.latest_date ?? "待核"} · {yieldSource(q)} {q.cn_yield_date ?? "观察日待核"} · 当前源
			{q.cn_yield_status ? sourceStatuses[q.cn_yield_status] : "状态待核"} · 源代际 {q.cn_yield_generation_id ?? "待核"}
		</p>
	);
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

export function MarketsObservations({ context, macro, industry, etf }: ObservationsProps) {
	const band = macro?.q1_erp_bands;
	const metrics = context?.metrics ?? [];
	return (
		<details className="border-b border-(--border-subtle) bg-(--surface-panel-base) px-4 py-1.5 text-xs text-(--text-secondary)">
			<summary className="w-fit cursor-pointer font-medium">核对市场数据</summary>
			<div className="grid gap-2 py-2 md:grid-cols-2">
				<div className="space-y-1">
					<p>
						申万一级 {industry?.trade_date ?? "待核"} · 有效 {industry?.effective_formal_count ?? "—"}/
						{industry?.expected_formal_count ?? "—"} · 读取代际 {industry?.lake_generation_id ?? "待核"}
					</p>
					<p>
						ETF {etf?.trade_date ?? "待核"} · {etf?.groups?.reduce((n, g) => n + g.count, 0) ?? "—"} 只 · 读取代际{" "}
						{etf?.lake_generation_id ?? "待核"}
					</p>
					<p>
						ERP · 有效样本 {band?.effective_obs_count ?? "—"}/{band?.calendar_obs_count ?? "—"} · 读取代际{" "}
						{macro?.lake_generation_id ?? "待核"}
					</p>
					{band && <ErpObservations band={band} />}
				</div>
				<div className="max-h-40 space-y-1 overflow-auto wrap-anywhere">
					{metrics.length === 0 ? (
						<p>市场模型暂无可核对的观测</p>
					) : (
						metrics.map((metric) => (
							<p key={metric.name}>
								{metricTitle(metric.name)} · {metric.observed_on ?? "日期待核"} ·{" "}
								{metric.observation_count?.toLocaleString("zh-CN") ?? "—"}{" "}
								{metric.name === "a_share_breadth" ? "只" : "个观测"} · {metric.evidence_ref}
							</p>
						))
					)}
				</div>
			</div>
		</details>
	);
}
