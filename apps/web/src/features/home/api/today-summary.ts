import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { assertQueryClockPair } from "@/lib/format-market";

export type TodaySummaryResponse = components["schemas"]["TodaySummaryResponse"];
export type MarketBreadthResponse = components["schemas"]["MarketBreadthResponse"];
export type TodayAccountPnlResponse = components["schemas"]["TodayAccountPnlResponse"];
export type TodayHoldingContributionResponse = components["schemas"]["TodayHoldingContributionResponse"];
export type MacroSentimentPulseResponse = components["schemas"]["MacroSentimentPulseResponse"];
export type WatchlistAlertResponse = components["schemas"]["WatchlistAlertResponse"];
export type TodayStrategySignalItem = components["schemas"]["TodayStrategySignalItem"];

export interface HomeAccountOption {
	readonly accountId: string;
	readonly name: string;
	readonly kind: "manual" | "paper";
}

export interface TodaySummaryRequest {
	readonly accountId?: string | undefined;
	readonly watchlistIds?: readonly number[] | undefined;
	readonly asOfDate?: string | undefined;
	readonly phase?: QueryClockPhase | undefined;
}

export interface TodayHoldingContributionViewModel {
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly soldContribution: number;
	readonly heldContribution: number;
	readonly preFeePnl: number;
}

export interface TodayAccountPnlViewModel {
	readonly accountId: string;
	readonly accountName: string;
	readonly accountKind: "manual" | "paper";
	readonly asOf: string;
	readonly prevAsOf: string | null;
	readonly prevEquity: number;
	readonly currEquity: number;
	readonly equityChange: number;
	readonly grossHoldingPnl: number;
	readonly feesAndTaxes: number;
	readonly dailyHoldingPnlAfterFees: number;
	readonly cashIncome: number;
	readonly netExternalFlow: number;
	readonly netSecurityTransfers: number;
	readonly reconciles: boolean;
	readonly valuationComplete: boolean;
	readonly missingPriceInstruments: readonly number[];
	readonly contributions: readonly TodayHoldingContributionViewModel[];
}

/**
 * Resolve user's `defaultHomeAccount` preference into an HTTP `account_id` query parameter.
 *
 * - Generic kind placeholders ("model" | "manual" | "paper") map to a real listed account
 *   of that kind (or undefined so the server selects its default).
 * - When `availableAccounts` is loaded and non-empty, stale/deleted account IDs fall back
 *   to `undefined` (server default) rather than triggering a fatal 404 on Today.
 */
export function resolveHomeAccountId(
	defaultHomeAccount: string,
	availableAccounts: readonly HomeAccountOption[],
): string | undefined {
	const trimmed = defaultHomeAccount.trim();
	if (!trimmed || trimmed === "model") return undefined;
	const exact = availableAccounts.find((account) => account.accountId === trimmed);
	if (exact) return exact.accountId;
	if (trimmed === "manual" || trimmed === "paper") {
		return availableAccounts.find((account) => account.kind === trimmed)?.accountId;
	}
	if (availableAccounts.length > 0) {
		return undefined;
	}
	return trimmed;
}

export function parseDecimalNumber(value: string | number | null | undefined): number {
	if (typeof value === "number") return Number.isFinite(value) ? value : 0;
	if (typeof value !== "string") return 0;
	const parsed = Number(value);
	return Number.isFinite(parsed) ? parsed : 0;
}

export function formatSignedCny(value: number): string {
	const abs = Math.abs(value).toLocaleString("en-US", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	});
	if (value > 0) return `+${abs}`;
	if (value < 0) return `−${abs}`;
	return abs;
}

export function adaptTodayAccountPnl(raw: TodayAccountPnlResponse | null | undefined): TodayAccountPnlViewModel | null {
	if (!raw) return null;
	const contributions = (raw.contributions ?? []).map((item) => ({
		instrumentId: item.instrument_id,
		tsCode: item.ts_code ?? `#${item.instrument_id}`,
		name: item.name ?? `#${item.instrument_id}`,
		soldContribution: parseDecimalNumber(item.sold_contribution),
		heldContribution: parseDecimalNumber(item.held_contribution),
		preFeePnl: parseDecimalNumber(item.pre_fee_pnl),
	}));
	return {
		accountId: raw.account_id,
		accountName: raw.account_name,
		accountKind: raw.account_kind === "paper" ? "paper" : "manual",
		asOf: raw.as_of,
		prevAsOf: raw.prev_as_of ?? null,
		prevEquity: parseDecimalNumber(raw.prev_equity),
		currEquity: parseDecimalNumber(raw.curr_equity),
		equityChange: parseDecimalNumber(raw.equity_change),
		grossHoldingPnl: parseDecimalNumber(raw.gross_holding_pnl),
		feesAndTaxes: parseDecimalNumber(raw.fees_and_taxes),
		dailyHoldingPnlAfterFees: parseDecimalNumber(raw.daily_holding_pnl_after_fees),
		cashIncome: parseDecimalNumber(raw.cash_income),
		netExternalFlow: parseDecimalNumber(raw.net_external_flow),
		netSecurityTransfers: parseDecimalNumber(raw.net_security_transfers),
		reconciles: Boolean(raw.reconciles),
		valuationComplete: raw.valuation_complete !== false,
		missingPriceInstruments: raw.missing_price_instruments ?? [],
		contributions,
	};
}

export async function fetchTodaySummary(request: TodaySummaryRequest = {}): Promise<TodaySummaryResponse> {
	const clockParams = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	const query: {
		account_id?: string;
		watchlist_ids?: number[];
		as_of_date?: string;
		phase?: QueryClockPhase;
	} = { ...clockParams };
	if (request.accountId) query.account_id = request.accountId;
	if (request.watchlistIds && request.watchlistIds.length > 0) {
		query.watchlist_ids = [...request.watchlistIds];
	}
	return apiClient.get("/api/v1/today/summary", {
		params: { query },
	});
}
