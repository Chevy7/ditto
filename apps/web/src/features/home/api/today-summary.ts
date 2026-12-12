import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";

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

const PLACEHOLDER_ACCOUNT_KINDS = new Set(["model", "manual", "paper"]);

/**
 * Resolve user's `defaultHomeAccount` preference into an HTTP `account_id` query parameter.
 * Generic kind placeholders ("model" | "manual" | "paper") map to a real listed account of
 * that kind (or undefined so the server selects its default) instead of sending a literal
 * placeholder ID that would 404.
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
	return PLACEHOLDER_ACCOUNT_KINDS.has(trimmed) ? undefined : trimmed;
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

export function formatSignedPct(ratio: number | null | undefined, digits = 2): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
	const pct = ratio * 100;
	const abs = Math.abs(pct).toFixed(digits);
	if (pct > 0) return `+${abs}%`;
	if (pct < 0) return `−${abs}%`;
	return `${abs}%`;
}

export function formatCnyAmount(amount: number | null | undefined): string {
	if (amount === null || amount === undefined || !Number.isFinite(amount)) return "—";
	const abs = Math.abs(amount);
	const sign = amount < 0 ? "−" : "";
	if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿`;
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(2)}万`;
	return `${sign}${Math.round(abs)}`;
}

export async function fetchTodaySummary(request: TodaySummaryRequest = {}): Promise<TodaySummaryResponse> {
	const hasDate = request.asOfDate !== undefined;
	const hasPhase = request.phase !== undefined;
	if (hasDate !== hasPhase) {
		throw new Error("QueryClock asOfDate 与 phase 必须成对提供");
	}
	const query: {
		account_id?: string;
		watchlist_ids?: number[];
		as_of_date?: string;
		phase?: QueryClockPhase;
	} = {};
	if (request.accountId) query.account_id = request.accountId;
	if (request.watchlistIds && request.watchlistIds.length > 0) {
		query.watchlist_ids = [...request.watchlistIds];
	}
	if (request.asOfDate && request.phase) {
		query.as_of_date = request.asOfDate;
		query.phase = request.phase;
	}
	return apiClient.get("/api/v1/today/summary", {
		params: { query },
	});
}
