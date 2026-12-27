const BENCHMARK_FALLBACK_LABEL: Record<string, string> = {
	cash_proxy_missing_prices: "缺少可用市场行情，相应时段以零收益现金代理",
	no_pit_visible_index_weights: "该时段没有当时可见的指数成分权重",
	no_active_portfolio_periods: "这些时段没有持仓",
	index_weights_missing: "指数成分权重缺失",
	index_constituent_prices_missing: "指数成分股价格缺失",
	unavailable: "模型组合分段收益不可用",
};

export function usesCashProxy(reason: string | null | undefined): boolean {
	return reason?.startsWith("cash_proxy_missing_prices(") ?? false;
}

/**
 * The backend reason is ``<code>(<fallen>/<total> periods)``; known codes read in
 * Chinese and an unknown one stays visible as is instead of being hidden.
 */
export function benchmarkFallbackLabel(reason: string): string {
	const match = /^([a-z_]+)(?:\((\d+)\/(\d+) periods\))?$/u.exec(reason);
	if (!match?.[1]) return reason;
	const label = BENCHMARK_FALLBACK_LABEL[match[1]] ?? match[1];
	return match[2] && match[3] ? `${label}（${match[2]}/${match[3]} 个时段）` : label;
}
