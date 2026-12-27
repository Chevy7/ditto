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

export function benchmarkCoverage(reason: string | null | undefined, periodCount?: number) {
	if (periodCount === 0 || reason === "no_active_portfolio_periods") {
		return { available: false, cashProxy: false, label: NO_PERIODS };
	}
	const parts = reason?.split("+").map(benchmarkPart) ?? [];
	const cashProxy = parts.some((item) => item.code === "cash_proxy_missing_prices");
	return { available: true, cashProxy, label: parts.map((item) => item.label).join(" · ") };
}

/** Unknown reasons remain visible with their original text. */
export function benchmarkFallbackLabel(reason: string): string {
	return benchmarkCoverage(reason).label;
}

function benchmarkPart(reason: string) {
	const match = /^([a-z_]+)(?:\((\d+)\/(\d+) periods\))?$/u.exec(reason);
	if (!match?.[1]) return { code: null, label: reason };
	const label = BENCHMARK_FALLBACK_LABEL[match[1]] ?? match[1];
	return { code: match[1], label: match[2] && match[3] ? `${label}（${match[2]}/${match[3]} 个时段）` : label };
}
