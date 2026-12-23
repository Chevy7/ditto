import type { DatasetHealthEntry } from "../api/system";

export type QueryKeyPrefix = readonly string[];

const TODAY_PREFIX: QueryKeyPrefix = ["today", "summary"];
const MARKETS_PREFIX: QueryKeyPrefix = ["markets-v2"];
const MARKETS_LIVE_OVERVIEW_PREFIX: QueryKeyPrefix = ["markets-v2", "live-overview"];
const MARKETS_CALENDAR_PREFIX: QueryKeyPrefix = ["markets-calendar"];
const MARKET_EVIDENCE_PREFIX: QueryKeyPrefix = ["market-evidence"];
const INSTRUMENTS_PREFIX: QueryKeyPrefix = ["instruments"];
const INSTRUMENT_DUAL_CONTEXT_PREFIX: QueryKeyPrefix = ["instrument-dual-context"];
const WATCHLIST_PREFIX: QueryKeyPrefix = ["watchlist-items"];
const SCREENER_PREFIX: QueryKeyPrefix = ["screener-v2"];
const SIGNALS_PREFIX: QueryKeyPrefix = ["portfolio-signals-v2"];
const RISK_PREFIX: QueryKeyPrefix = ["portfolio-risk-v2"];
const REVIEW_PREFIX: QueryKeyPrefix = ["portfolio-review-cockpit"];
const TRADING_PREFIX: QueryKeyPrefix = ["trading"];
const FACTOR_LAB_PREFIX: QueryKeyPrefix = ["research", "factor-lab"];
const H10_RATES_PREFIX: QueryKeyPrefix = ["h10-rates"];

/**
 * Authoritative mapping from physical Tier 1 lake dataset keys to the
 * active frontend query-key prefixes that consume them.
 *
 * Low-priority / cross-market tables (e.g. `crypto_bar_daily`, `fut_global_bar_daily`)
 * only map to their own niche prefixes so unrelated stock/portfolio views never
 * refetch unnecessarily when those datasets advance generations.
 */
export const DATASET_QUERY_PREFIX_MAP: Readonly<Record<string, readonly QueryKeyPrefix[]>> = {
	eq_bar_daily: [
		TODAY_PREFIX,
		MARKETS_PREFIX,
		INSTRUMENTS_PREFIX,
		INSTRUMENT_DUAL_CONTEXT_PREFIX,
		WATCHLIST_PREFIX,
		SCREENER_PREFIX,
		SIGNALS_PREFIX,
		RISK_PREFIX,
		REVIEW_PREFIX,
		TRADING_PREFIX,
		FACTOR_LAB_PREFIX,
	],
	etf_bar_daily: [
		TODAY_PREFIX,
		MARKETS_PREFIX,
		INSTRUMENTS_PREFIX,
		WATCHLIST_PREFIX,
		SCREENER_PREFIX,
		SIGNALS_PREFIX,
		RISK_PREFIX,
		REVIEW_PREFIX,
		TRADING_PREFIX,
	],
	idx_bar_daily: [TODAY_PREFIX, MARKETS_PREFIX, INSTRUMENTS_PREFIX, SIGNALS_PREFIX, RISK_PREFIX, REVIEW_PREFIX],
	eq_valuation_daily: [TODAY_PREFIX, MARKETS_PREFIX, INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	eq_moneyflow_daily: [MARKETS_PREFIX, INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	eq_chip_distribution_daily: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	eq_margin_daily: [MARKETS_PREFIX, INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	eq_limit_list_daily: [TODAY_PREFIX, MARKETS_PREFIX, SIGNALS_PREFIX],
	fin_statement_vintages: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	fin_metric_vintages: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	idx_valuation_daily: [TODAY_PREFIX, MARKETS_PREFIX, REVIEW_PREFIX],
	idx_weight_monthly: [MARKETS_PREFIX, REVIEW_PREFIX],
	etf_nav_daily: [TODAY_PREFIX, MARKETS_PREFIX, INSTRUMENTS_PREFIX, SIGNALS_PREFIX],
	corp_dividend_events: [TODAY_PREFIX, INSTRUMENTS_PREFIX, TRADING_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	etf_dividend_events: [TODAY_PREFIX, INSTRUMENTS_PREFIX, TRADING_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_earnings_forecast: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX, MARKET_EVIDENCE_PREFIX],
	corp_insider_trades: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_unlock_events: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_equity_pledge_weekly: [INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	corp_shareholder_count: [INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	macro_cn_indicator_vintages: [TODAY_PREFIX, MARKETS_PREFIX, REVIEW_PREFIX],
	macro_us_indicator_vintages: [TODAY_PREFIX, MARKETS_PREFIX],
	rate_cn_yield_daily: [TODAY_PREFIX, MARKETS_PREFIX, H10_RATES_PREFIX],
	rate_us_yield_daily: [TODAY_PREFIX, MARKETS_PREFIX, H10_RATES_PREFIX],
	// Low-priority / cross-market tables strictly isolated to cross-market live overview.
	crypto_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fut_global_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fut_cn_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fut_index_basis_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fx_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	commodity_spot_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	idx_global_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	cb_bar_daily: [INSTRUMENTS_PREFIX],
	rate_exchange_repo_daily: [TRADING_PREFIX],
};

export const ALL_LIVE_DOMAIN_QUERY_PREFIXES: readonly QueryKeyPrefix[] = [
	TODAY_PREFIX,
	MARKETS_PREFIX,
	MARKETS_CALENDAR_PREFIX,
	MARKET_EVIDENCE_PREFIX,
	INSTRUMENTS_PREFIX,
	INSTRUMENT_DUAL_CONTEXT_PREFIX,
	WATCHLIST_PREFIX,
	SCREENER_PREFIX,
	SIGNALS_PREFIX,
	RISK_PREFIX,
	REVIEW_PREFIX,
	TRADING_PREFIX,
	FACTOR_LAB_PREFIX,
	H10_RATES_PREFIX,
];

export function buildDatasetGenerationMap(
	datasets: readonly Pick<DatasetHealthEntry, "dataset_key" | "lake_generation_id">[],
): Record<string, number> {
	const map: Record<string, number> = {};
	for (const entry of datasets) {
		map[entry.dataset_key] = entry.lake_generation_id;
	}
	return map;
}

/** Return dataset keys whose `lake_generation_id` strictly increased vs `prev`. */
export function diffDatasetGenerations(
	prev: Readonly<Record<string, number>>,
	next: Readonly<Record<string, number>>,
): readonly string[] {
	const changed: string[] = [];
	for (const [datasetKey, nextGen] of Object.entries(next)) {
		const prevGen = prev[datasetKey];
		if (prevGen !== undefined && nextGen > prevGen) {
			changed.push(datasetKey);
		}
	}
	return changed;
}

/** Resolve deduplicated TanStack Query key prefixes affected by `changedDatasets`. */
export function resolveAffectedQueryPrefixes(changedDatasets: readonly string[]): readonly QueryKeyPrefix[] {
	const seen = new Set<string>();
	const prefixes: QueryKeyPrefix[] = [];
	for (const datasetKey of changedDatasets) {
		const mapped = DATASET_QUERY_PREFIX_MAP[datasetKey];
		if (!mapped) continue;
		for (const prefix of mapped) {
			const sig = prefix.join("\0");
			if (!seen.has(sig)) {
				seen.add(sig);
				prefixes.push(prefix);
			}
		}
	}
	return prefixes;
}

export function queryKeyMatchesPrefix(queryKey: readonly unknown[], prefix: QueryKeyPrefix): boolean {
	if (queryKey.length < prefix.length) return false;
	for (let i = 0; i < prefix.length; i += 1) {
		if (queryKey[i] !== prefix[i]) return false;
	}
	return true;
}
