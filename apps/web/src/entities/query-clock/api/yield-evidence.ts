import type { components } from "@/api/generated/schema";

type Source = components["schemas"]["YieldEvidenceResponse"];

const names = {
	rate_cn_yield_daily: "中债",
	macro_cn_indicator_vintages: "宏观利率",
	rate_us_yield_daily: "美债",
	macro_us_indicator_vintages: "美债（宏观）",
} as const;

const statuses = {
	ready: "就绪",
	degraded: "降级",
	empty_suspect: "疑似缺数",
	failed: "失败",
	optional_skip: "已跳过",
	pending: "待更新",
} as const;

export function yieldEvidence(source: Source | null | undefined) {
	const label = source ? names[source.source] : "利率来源待核";
	const status = source?.status ? statuses[source.status] : "状态待核";
	const notice = source?.status === "ready" ? "" : status;
	const coverage =
		source?.first_date && source.last_date
			? `${source.first_date} 至 ${source.last_date} · ${source.observation_count} 个观测`
			: source?.observation_count === 0
				? "0 个观测"
				: "覆盖待核";
	const publication = `当前源${status} · 源代际 ${source?.generation_id ?? "待核"}`;
	return {
		label,
		notice,
		publication,
		asOf: source?.last_date ?? "日期待核",
		evidence: `${label} · ${coverage} · ${publication}`,
	};
}
