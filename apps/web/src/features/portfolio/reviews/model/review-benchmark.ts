import type { BrinsonAttributionChartProps } from "@/components/data";
import type { ReviewCockpitResponse } from "../../api/review-cockpit";

const NO_PERIODS = "没有可供比较的归因时段";
const BENCHMARK_FALLBACK_LABEL: Record<string, string> = {
	cash_proxy_missing_prices: "缺少可用市场行情，相应时段以零收益现金代理",
	equal_weight_fallback: "行业等权",
	index_weights: "指数权重",
	previous_prices_only: "其中仅沿用前值",
	no_pit_visible_index_weights: "该时段没有当时可见的指数成分权重",
	no_active_portfolio_periods: NO_PERIODS,
	index_weights_missing: "指数成分权重缺失",
	index_constituent_prices_missing: "指数成分股价格缺失",
	unavailable: "模型组合分段收益不可用",
};

/** Render the same coverage and missing-period semantics on screen and in the export. */
export function reviewBenchmark(br: ReviewCockpitResponse["brinson"]) {
	const reason = br.benchmark_fallback_reason;
	if (br.periods_count === 0 || reason === "no_active_portfolio_periods") {
		return { chart: null, summary: NO_PERIODS, markdown: `- Brinson 归因 · ${NO_PERIODS}` };
	}
	const parts = reason?.split("+").map(benchmarkPart) ?? [];
	const cashProxy = parts.some((item) => item.code === "cash_proxy_missing_prices");
	const benchmarkLabel = parts.map((item) => item.label).join(" · ");
	const excessPct = br.excess_return * 100;
	const brinsonExcessText =
		Math.abs(excessPct) < 0.005 ? "0.00%" : `${excessPct > 0 ? "+" : "−"}${Math.abs(excessPct).toFixed(2)}%`;
	const chart: BrinsonAttributionChartProps = {
		portfolioReturn: br.portfolio_return,
		benchmarkReturn: br.benchmark_return,
		excessReturn: br.excess_return,
		totalAllocation: br.total_allocation,
		totalSelection: br.total_selection,
		totalInteraction: br.total_interaction,
		residualError: br.residual_error,
		benchmarkIndexCode: br.benchmark_code,
		benchmarkCaliber: cashProxy ? "cash_proxy" : br.benchmark_caliber,
		benchmarkFallbackReason: benchmarkLabel,
		buckets: br.buckets.map((b) => ({
			bucket: b.bucket,
			avgPortfolioWeight: b.avg_portfolio_weight,
			avgBenchmarkWeight: b.avg_benchmark_weight,
			portfolioReturn: b.portfolio_return,
			benchmarkReturn: b.benchmark_return,
			allocationEffect: b.allocation_effect,
			selectionEffect: b.selection_effect,
			interactionEffect: b.interaction_effect,
			totalEffect: b.total_effect,
		})),
	};
	return {
		chart,
		summary: `${benchmarkLabel ? `${benchmarkLabel} · ` : ""}超额 ${brinsonExcessText}`,
		markdown: `- Brinson 归因${benchmarkLabel ? `（${benchmarkLabel}）` : ""}：超额 ${(br.excess_return * 100).toFixed(2)}% = 配置 ${(br.total_allocation * 100).toFixed(2)}% + 选股 ${(br.total_selection * 100).toFixed(2)}% + 交互 ${(br.total_interaction * 100).toFixed(2)}%`,
	};
}

/** Unknown reasons remain visible with their original text. */
function benchmarkPart(reason: string) {
	const match = /^([a-z_]+)(?:\((\d+)\/(\d+) periods\))?$/u.exec(reason);
	if (!match?.[1]) return { code: null, label: reason };
	const label = BENCHMARK_FALLBACK_LABEL[match[1]] ?? match[1];
	return { code: match[1], label: match[2] && match[3] ? `${label}（${match[2]}/${match[3]} 个时段）` : label };
}
