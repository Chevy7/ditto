import type { Query, QueryClient } from "@tanstack/react-query";
import { type QueryClockPhase, useQueryClockStore } from "@/features/shell";
import type { DatasetHealthEntry } from "../api/system";

export type QueryKeyPrefix = readonly [string, ...string[]];

const TODAY_PREFIX: QueryKeyPrefix = ["today", "summary"];
const MARKETS_PREFIX: QueryKeyPrefix = ["markets"];
const MARKETS_MACRO_PREFIX: QueryKeyPrefix = ["markets", "macro"];
const MACRO_OVERVIEW_PREFIX: QueryKeyPrefix = ["markets", "macro-overview"];
const MARKETS_INDUSTRY_PREFIX: QueryKeyPrefix = ["markets", "industry"];
const MARKETS_ETF_PREFIX: QueryKeyPrefix = ["markets", "etf"];
const CONTEXT_PREFIX: QueryKeyPrefix = ["market-evidence", "context"];
const MARKETS_LIVE_OVERVIEW_PREFIX: QueryKeyPrefix = ["markets", "live-overview"];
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
 * Authoritative 1-to-1 mapping from all 39 physical Tier 1 lake dataset keys
 * (`packages/data/src/ditto_data/lake/layout.py`) to the active frontend
 * query-key prefixes that consume them.
 *
 * Low-priority / cross-market tables (e.g. `crypto_bar_daily`, `fut_global_bar_daily`)
 * only map to their own niche prefixes so unrelated stock/portfolio views never
 * refetch unnecessarily when those datasets advance generations.
 */
export const DATASET_QUERY_PREFIX_MAP: Readonly<Record<string, readonly QueryKeyPrefix[]>> = {
	// --- Equities (7 tables) ---
	eq_bar_daily: [
		TODAY_PREFIX,
		INSTRUMENTS_PREFIX,
		INSTRUMENT_DUAL_CONTEXT_PREFIX,
		WATCHLIST_PREFIX,
		SCREENER_PREFIX,
		SIGNALS_PREFIX,
		RISK_PREFIX,
		REVIEW_PREFIX,
		TRADING_PREFIX,
		FACTOR_LAB_PREFIX,
		MARKETS_MACRO_PREFIX,
		MARKETS_INDUSTRY_PREFIX,
		CONTEXT_PREFIX,
	],
	eq_valuation_daily: [TODAY_PREFIX, INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX, MARKETS_INDUSTRY_PREFIX],
	eq_moneyflow_daily: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	eq_chip_distribution_daily: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	eq_limit_hit_daily: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_MACRO_PREFIX],
	eq_dragon_tiger_seat_daily: [INSTRUMENTS_PREFIX],
	eq_margin_daily: [INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	// --- ETFs (3 tables) ---
	etf_bar_daily: [
		TODAY_PREFIX,
		INSTRUMENTS_PREFIX,
		WATCHLIST_PREFIX,
		SCREENER_PREFIX,
		SIGNALS_PREFIX,
		RISK_PREFIX,
		REVIEW_PREFIX,
		TRADING_PREFIX,
		MARKETS_ETF_PREFIX,
	],
	etf_nav_daily: [TODAY_PREFIX, INSTRUMENTS_PREFIX, SIGNALS_PREFIX, MARKETS_ETF_PREFIX],
	etf_dividend_events: [TODAY_PREFIX, INSTRUMENTS_PREFIX, TRADING_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	// --- Indices (5 tables) ---
	idx_bar_daily: [
		TODAY_PREFIX,
		INSTRUMENTS_PREFIX,
		SIGNALS_PREFIX,
		RISK_PREFIX,
		REVIEW_PREFIX,
		MARKETS_MACRO_PREFIX,
		MACRO_OVERVIEW_PREFIX,
		CONTEXT_PREFIX,
	],
	idx_global_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX, MARKETS_MACRO_PREFIX, MACRO_OVERVIEW_PREFIX, CONTEXT_PREFIX],
	idx_valuation_daily: [TODAY_PREFIX, REVIEW_PREFIX, MARKETS_MACRO_PREFIX, MACRO_OVERVIEW_PREFIX],
	idx_constituent_weight_monthly: [REVIEW_PREFIX],
	idx_sector_moneyflow_daily: [FACTOR_LAB_PREFIX, MARKETS_INDUSTRY_PREFIX],
	// --- Futures, Crypto, Rates, FX & Commodities (8 tables) ---
	fut_cn_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fut_global_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	fut_index_basis_daily: [MARKETS_LIVE_OVERVIEW_PREFIX, MARKETS_MACRO_PREFIX],
	crypto_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX],
	rate_cn_yield_daily: [TODAY_PREFIX, H10_RATES_PREFIX, MARKETS_MACRO_PREFIX, MACRO_OVERVIEW_PREFIX],
	rate_us_yield_daily: [TODAY_PREFIX, H10_RATES_PREFIX, MARKETS_MACRO_PREFIX],
	fx_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX, MARKETS_MACRO_PREFIX, MACRO_OVERVIEW_PREFIX],
	commodity_spot_bar_daily: [MARKETS_LIVE_OVERVIEW_PREFIX, MARKETS_MACRO_PREFIX, MACRO_OVERVIEW_PREFIX],
	// --- Financials (3 tables) ---
	fin_statement_vintages: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	fin_metric_vintages: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	fin_earnings_events: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	// --- Corporate Events & Pledge (6 tables) ---
	corp_dividend_events: [TODAY_PREFIX, INSTRUMENTS_PREFIX, TRADING_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_repurchase_events: [INSTRUMENTS_PREFIX, MARKETS_CALENDAR_PREFIX, FACTOR_LAB_PREFIX],
	corp_share_unlock_events: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_insider_trade_events: [TODAY_PREFIX, SIGNALS_PREFIX, MARKETS_CALENDAR_PREFIX],
	corp_holder_count_events: [INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	corp_equity_pledge_weekly: [INSTRUMENTS_PREFIX, FACTOR_LAB_PREFIX],
	// --- Reference Intervals (3 tables) ---
	ref_industry_intervals: [
		INSTRUMENTS_PREFIX,
		SCREENER_PREFIX,
		FACTOR_LAB_PREFIX,
		RISK_PREFIX,
		MARKETS_INDUSTRY_PREFIX,
	],
	ref_security_status_intervals: [TODAY_PREFIX, INSTRUMENTS_PREFIX, SCREENER_PREFIX, SIGNALS_PREFIX],
	ref_margin_eligibility_intervals: [INSTRUMENTS_PREFIX, SCREENER_PREFIX, FACTOR_LAB_PREFIX],
	// --- Macro Vintages (2 tables) ---
	macro_us_indicator_vintages: [TODAY_PREFIX, MARKETS_MACRO_PREFIX, CONTEXT_PREFIX],
	macro_cn_indicator_vintages: [
		TODAY_PREFIX,
		REVIEW_PREFIX,
		MARKETS_MACRO_PREFIX,
		MACRO_OVERVIEW_PREFIX,
		CONTEXT_PREFIX,
	],
	// --- Convertible Bonds & Exchange Repo (2 tables) ---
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

export interface DataHealthSyncState {
	committedClock: { readonly date: string; readonly phase: QueryClockPhase } | null;
	observedSources: ReadonlyMap<string, DatasetHealthEntry> | null;
	refreshingClock: { readonly date: string; readonly phase: QueryClockPhase } | null;
	readonly pendingDatasets: Set<string>;
	lastProcessedUpdatedAt: number;
	syncToken: number;
}

function isHistorical(query: Query): boolean {
	return query.queryKey.some(
		(segment) => typeof segment === "object" && segment !== null && "mode" in segment && segment.mode === "historical",
	);
}

// A positive primary-source observation count rules out the macro fallback.
// Missing, failed or still-changing evidence must be rechecked.
function hasDailyYield(query: Query): boolean {
	const { status, fetchStatus, isInvalidated, data } = query.state;
	if (status !== "success" || fetchStatus !== "idle" || isInvalidated) return false;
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

// A paused request may outlive several health polls. Retire it once.
const retiringReads = new WeakSet<Promise<unknown>>();

function retireHistoricalRead(query: Query) {
	const pending = query.promise;
	if (!pending || query.state.fetchStatus === "idle" || retiringReads.has(pending)) return;
	retiringReads.add(pending);
	// Success would otherwise erase the invalidation. Never move the reader's clock.
	void pending.then(
		() => query.invalidate(),
		() => undefined,
	);
}

function invalidateChangedSources(
	queryClient: QueryClient,
	changedDatasets: readonly string[],
	historical: boolean,
): Query[] {
	const prefixes = resolveAffectedQueryPrefixes(changedDatasets);
	if (prefixes.length === 0) return [];
	// The overview and full macro response both select the primary Chinese
	// yield before trying vintages. A simultaneous change to another input
	// of either view must still refresh that view.
	const independentOfFallback = changedDatasets.includes("macro_cn_indicator_vintages")
		? resolveAffectedQueryPrefixes(changedDatasets.filter((key) => key !== "macro_cn_indicator_vintages"))
		: prefixes;
	const refresh: Query[] = [];
	for (const query of queryClient.getQueryCache().getAll()) {
		const prefix = prefixes.find((candidate) => queryKeyMatchesPrefix(query.queryKey, candidate));
		if (!prefix) continue;
		const historyKey = isHistorical(query);
		// A snapshot-pinned request has no moving sources. Unpinned historical
		// reads stay visible and are re-evaluated only on a subsequent opening.
		const observed = query.meta?.["observedDatasets"];
		if (Array.isArray(observed)) {
			if (!changedDatasets.some((name) => observed.includes(name))) continue;
		} else if (historyKey) continue;
		if (
			(prefix === MACRO_OVERVIEW_PREFIX || prefix === MARKETS_MACRO_PREFIX) &&
			!independentOfFallback.includes(prefix) &&
			hasDailyYield(query)
		)
			continue;
		const active = query.isActive();
		if (active && (historical || historyKey)) {
			retireHistoricalRead(query);
		} else {
			void query.cancel({ revert: true });
			if (active) refresh.push(query);
		}
		query.invalidate();
	}
	return refresh;
}

async function refetchAndCountErrors(queryClient: QueryClient, activeQueries: readonly Query[]): Promise<number> {
	await Promise.allSettled(
		activeQueries.map((query) => queryClient.refetchQueries({ queryKey: query.queryKey, exact: true, type: "active" })),
	);
	return activeQueries.filter((query) => query.state.status === "error").length;
}

export interface LiveHealthTransitionInput {
	readonly queryClient: QueryClient;
	readonly sync: DataHealthSyncState;
	readonly token: number;
	readonly asOfDate: string;
	readonly phase: QueryClockPhase;
	readonly previousDate: string;
	readonly previousPhase: QueryClockPhase;
	readonly clockChanged: boolean;
	readonly sameTarget: boolean;
	readonly changedDatasets: readonly string[];
	readonly calendarQueryKey: readonly unknown[];
}

export async function syncLiveHealthTransition(input: LiveHealthTransitionInput): Promise<void> {
	const {
		queryClient,
		sync,
		token,
		asOfDate,
		phase,
		previousDate,
		previousPhase,
		clockChanged,
		sameTarget,
		changedDatasets,
		calendarQueryKey,
	} = input;
	if (sync.syncToken !== token) return;

	const store = useQueryClockStore.getState();
	const toRefresh = invalidateChangedSources(queryClient, changedDatasets, store.mode === "historical");
	if (store.mode === "historical") {
		sync.committedClock = { date: asOfDate, phase };

		sync.pendingDatasets.clear();
		store.setLiveBoundary(asOfDate, phase);
		store.setLiveRefreshError(null);
		if (previousDate !== asOfDate && !sameTarget) {
			void queryClient.invalidateQueries({ queryKey: calendarQueryKey });
		}
		return;
	}

	if (clockChanged) {
		if (previousDate !== asOfDate && !sameTarget) {
			void queryClient.invalidateQueries({ queryKey: calendarQueryKey });
		}
		store.setLiveBoundary(asOfDate, phase);
		await Promise.resolve();
		if (sync.syncToken !== token) return;

		const activeNewQueries = queryClient
			.getQueryCache()
			.findAll({ type: "active" })
			.filter(
				(q) =>
					!isHistorical(q) &&
					ALL_LIVE_DOMAIN_QUERY_PREFIXES.some((prefix) => queryKeyMatchesPrefix(q.queryKey, prefix)),
			);
		await Promise.allSettled(
			activeNewQueries.map((q) => {
				if (q.state.fetchStatus === "fetching" && q.promise) {
					return q.promise;
				}
				if (sameTarget && !q.state.isInvalidated) return Promise.resolve();
				return queryClient.refetchQueries({ queryKey: q.queryKey, exact: true, type: "active" });
			}),
		);
		if (sync.syncToken !== token) return;

		const currentState = useQueryClockStore.getState();
		if (currentState.mode !== "live") return;

		const failedCount = activeNewQueries.filter((q) => {
			const latest = queryClient.getQueryCache().find({ queryKey: q.queryKey, exact: true });
			return latest?.state.status === "error";
		}).length;

		if (failedCount > 0) {
			currentState.setLiveBoundary(previousDate, previousPhase);
			currentState.setLiveRefreshError({
				targetDate: asOfDate,
				targetPhase: phase,
				failedCount,
				message: `刷新至 ${asOfDate} 失败，已保留 ${previousDate} 快照`,
			});
			return;
		}
		sync.committedClock = { date: asOfDate, phase };

		sync.pendingDatasets.clear();
		currentState.setLiveRefreshError(null);
		return;
	}

	if (changedDatasets.length > 0) {
		const failedCount = await refetchAndCountErrors(queryClient, toRefresh);
		if (sync.syncToken !== token) return;
		const currentState = useQueryClockStore.getState();
		if (currentState.mode !== "live") return;
		if (failedCount > 0) {
			for (const ds of changedDatasets) {
				sync.pendingDatasets.add(ds);
			}
			currentState.setLiveRefreshError({
				targetDate: asOfDate,
				targetPhase: phase,
				failedCount,
				message: `数据源刷新失败（${changedDatasets.join(", ")}），当前仍显示旧快照`,
			});
		} else {
			sync.pendingDatasets.clear();
			currentState.setLiveRefreshError(null);
		}
	}
}
