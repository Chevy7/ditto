import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { assertQueryClockPair } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";

export type TodaySummaryResponse = components["schemas"]["TodaySummaryResponse"];
export type MarketBreadthResponse = components["schemas"]["MarketBreadthResponse"];
export type TodayAccountPnlResponse = components["schemas"]["TodayAccountPnlResponse"];
export type TodayHoldingContributionResponse = components["schemas"]["TodayHoldingContributionResponse"];
export type MacroSentimentPulseResponse = components["schemas"]["MacroSentimentPulseResponse"];
export type WatchlistAlertResponse = components["schemas"]["WatchlistAlertResponse"];
export type TodayStrategySignalItem = components["schemas"]["TodayStrategySignalItem"];
export type TodayPendingCorporateActionResponse = components["schemas"]["PendingCorporateActionResponse"];
export type TodayPreOpenCheckRequest = components["schemas"]["PreOpenCheckRequest"];
export type TodayPreOpenCheckResponse = components["schemas"]["PreOpenCheckResponse"];

export interface TodayPendingCorporateActionViewModel {
	readonly actionId: string;
	readonly accountId: string;
	readonly accountName: string;
	readonly actionKind:
		| "cash_dividend"
		| "stock_distribution"
		| "dividend_tax_withholding"
		| "dividend_tax_manual_verify";
	readonly instrumentId: number;
	readonly ticker: string;
	readonly instrumentName: string;
	readonly eventDate: string;
	readonly suggestedEventType: "dividend" | "split" | "tax";
	readonly suggestedQuantity: string;
	readonly suggestedGrossAmount: string;
	readonly idempotencyKey: string;
	readonly explanation: string;
}

export function adaptTodayPendingCorporateActions(
	raw: readonly TodayPendingCorporateActionResponse[] | null | undefined,
): readonly TodayPendingCorporateActionViewModel[] {
	return (raw ?? []).map((item) => ({
		actionId: item.action_id,
		accountId: item.account_id,
		accountName: item.account_name,
		actionKind: item.action_kind,
		instrumentId: item.instrument_id,
		ticker: item.ticker,
		instrumentName: item.instrument_name,
		eventDate: item.event_date,
		suggestedEventType: item.suggested_event_type,
		suggestedQuantity: String(item.suggested_quantity),
		suggestedGrossAmount: String(item.suggested_gross_amount),
		idempotencyKey: item.idempotency_key,
		explanation: item.explanation,
	}));
}

export async function bookTodayPendingCorporateAction(item: TodayPendingCorporateActionViewModel): Promise<void> {
	await apiClient.post("/api/v1/portfolio/accounts/{account_id}/events", {
		body: {
			actor: "local-user",
			attachment_refs: [],
			event_type: item.suggestedEventType,
			trade_date: item.eventDate,
			settlement_date: item.eventDate,
			instrument_id: item.instrumentId,
			quantity: item.suggestedQuantity,
			price: "0.0000",
			gross_amount: item.suggestedGrossAmount,
			fees: "0.00",
			tax: "0.00",
			note: item.explanation,
		},
		params: {
			path: { account_id: item.accountId },
			header: { "Idempotency-Key": item.idempotencyKey },
		},
	});
}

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

export interface HomeAccountSelectionResult {
	readonly accountId: string | undefined;
	readonly fallbackReason: string | null;
}

/**
 * Resolve user's `defaultHomeAccount` preference into an HTTP `account_id` query parameter
 * plus an explicit human-readable `fallbackReason` whenever the saved preference cannot
 * map directly to a real Manual/Paper valuation ledger.
 */
export function resolveHomeAccountSelection(
	defaultHomeAccount: string,
	availableAccounts: readonly HomeAccountOption[],
): HomeAccountSelectionResult {
	const trimmed = defaultHomeAccount.trim();
	if (!trimmed) {
		return { accountId: undefined, fallbackReason: null };
	}
	if (trimmed === "model") {
		const fallbackTarget = availableAccounts[0]?.name ?? "服务端默认账户";
		return {
			accountId: undefined,
			fallbackReason: `模型组合无独立实盘/模拟当日损益账本，已自动回退展示「${fallbackTarget}」。`,
		};
	}
	const exact = availableAccounts.find((account) => account.accountId === trimmed);
	if (exact) {
		return { accountId: exact.accountId, fallbackReason: null };
	}
	if (trimmed === "manual" || trimmed === "paper") {
		const matchedByKind = availableAccounts.find((account) => account.kind === trimmed);
		if (matchedByKind) {
			return { accountId: matchedByKind.accountId, fallbackReason: null };
		}
		if (availableAccounts.length > 0) {
			const kindLabel = trimmed === "manual" ? "手工账户" : "模拟账户";
			const fallbackTarget = availableAccounts[0]?.name ?? "服务端默认账户";
			return {
				accountId: undefined,
				fallbackReason: `偏好类别「${kindLabel}」下暂无可用账户，已自动回退展示「${fallbackTarget}」。`,
			};
		}
		return { accountId: undefined, fallbackReason: null };
	}
	if (availableAccounts.length > 0) {
		const fallbackTarget = availableAccounts[0]?.name ?? "服务端默认账户";
		return {
			accountId: undefined,
			fallbackReason: `偏好账户「${trimmed}」未在当前账户列表中找到，已自动回退展示「${fallbackTarget}」。`,
		};
	}
	return { accountId: trimmed, fallbackReason: null };
}

export function resolveHomeAccountId(
	defaultHomeAccount: string,
	availableAccounts: readonly HomeAccountOption[],
): string | undefined {
	return resolveHomeAccountSelection(defaultHomeAccount, availableAccounts).accountId;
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
	const contributions = (raw.contributions ?? []).map((item) => {
		const labels = instrumentFallbackLabels(item.instrument_id, item.ticker);
		return {
			instrumentId: item.instrument_id,
			tsCode: labels.tsCode,
			name: item.name ?? labels.name,
			soldContribution: parseDecimalNumber(item.sold_contribution),
			heldContribution: parseDecimalNumber(item.held_contribution),
			preFeePnl: parseDecimalNumber(item.pre_fee_pnl),
		};
	});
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

export interface TodayPreOpenSummaryViewModel {
	readonly executableCount: number;
	readonly chaseWarningCount: number;
	readonly blockedCount: number;
	readonly wave4Status: "ready" | "pending" | "unavailable";
	readonly nearUpLimitCount: number;
	readonly etfPremiumCount: number;
	readonly gapStopCount: number;
	readonly overnightMinefieldCount: number;
	readonly crossMarketAlertCount: number;
}

export function adaptTodayPreOpenCheck(dto: TodayPreOpenCheckResponse): TodayPreOpenSummaryViewModel {
	let nearUpLimitCount = 0;
	let etfPremiumCount = 0;
	let gapStopCount = 0;
	let overnightMinefieldCount = 0;
	for (const item of dto.items ?? []) {
		if (item.has_near_up_limit_warning) nearUpLimitCount += 1;
		if (item.has_etf_nav_premium_warning) etfPremiumCount += 1;
		if (item.has_gap_below_stop_loss_warning) gapStopCount += 1;
		overnightMinefieldCount += item.overnight_minefields?.length ?? 0;
	}
	return {
		executableCount: dto.executable_count,
		chaseWarningCount: dto.chase_warning_count,
		blockedCount: dto.blocked_count,
		wave4Status: dto.wave4_status,
		nearUpLimitCount,
		etfPremiumCount,
		gapStopCount,
		overnightMinefieldCount,
		crossMarketAlertCount: dto.cross_market_overnight_alerts?.length ?? 0,
	};
}

export async function runTodayPreOpenCheck(
	body: TodayPreOpenCheckRequest,
	signal?: AbortSignal,
): Promise<TodayPreOpenCheckResponse> {
	return apiClient.post("/api/v1/portfolio/signals/pre-open-check", {
		body,
		...(signal ? { signal } : {}),
	});
}
