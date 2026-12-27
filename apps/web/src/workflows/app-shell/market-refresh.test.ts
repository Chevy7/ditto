import { describe, expect, it } from "vitest";
import { currentMarketContextKeys, marketsKeys } from "@/features/markets/queries/markets-queries";
import {
	queryKeyMatchesPrefix,
	resolveAffectedQueryPrefixes,
} from "@/features/system/model/dataset-cache-invalidation";

const clock = { mode: "live", asOfDate: "2026-12-26", phase: "PRE_OPEN" } as const;
const active = {
	context: currentMarketContextKeys.current(undefined, clock),
	macro: marketsKeys.macro(10, clock),
	overview: marketsKeys.macro(10, clock, "overview"),
	industry: marketsKeys.industry(clock),
	etf: marketsKeys.etf(clock),
	live: marketsKeys.liveOverview(),
};
describe("generation refreshes only the market views that consume a repaired source", () => {
	it.each([
		["rate_cn_yield_daily", ["macro", "overview"]],
		["rate_us_yield_daily", ["macro"]],
		["eq_limit_hit_daily", ["macro"]],
		["macro_us_indicator_vintages", ["context", "macro"]],
		["idx_bar_daily", ["context", "macro", "overview"]],
		["fx_bar_daily", ["macro", "overview", "live"]],
		["commodity_spot_bar_daily", ["macro", "overview", "live"]],
		["eq_bar_daily", ["context", "macro", "industry"]],
		["etf_nav_daily", ["etf"]],
		["idx_global_bar_daily", ["context", "macro", "overview", "live"]],
		["idx_sector_moneyflow_daily", ["industry"]],
		["macro_cn_indicator_vintages", ["context", "macro", "overview"]],
		["idx_valuation_daily", ["macro", "overview"]],
		["fin_earnings_events", []],
		["fut_index_basis_daily", ["macro", "live"]],
	] as const)("%s", (dataset, expected) => {
		const prefixes = resolveAffectedQueryPrefixes([dataset, dataset]);
		expect(
			Object.entries(active)
				.filter(([, key]) => prefixes.some((prefix) => queryKeyMatchesPrefix(key, prefix)))
				.map(([domain]) => domain),
		).toEqual(expected);
	});
});
