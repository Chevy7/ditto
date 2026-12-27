import type { StrategyLifecycleState, StrategySpecResponse } from "../api/strategy";

export const STRATEGY_STATE_NAMES: Readonly<Record<StrategyLifecycleState, string>> = {
	draft: "草稿",
	active: "已激活",
	archived: "已归档",
};

export function priceRule(mode: StrategySpecResponse["paper_price_mode"]) {
	return mode === "next_open" ? "次日开盘" : "次日 VWAP";
}
