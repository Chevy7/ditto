import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { assertQueryClockPair } from "@/lib/format-market";
import { parseInstrumentId } from "./instrument-workspace";

export type InstrumentRiskProfile = components["schemas"]["InstrumentRiskProfileResponse"];
export type ShareFloatEvent = components["schemas"]["ShareFloatEventResponse"];
export type HolderTradeEvent = components["schemas"]["HolderTradeEventResponse"];
export type RepurchaseEvent = components["schemas"]["RepurchaseEventResponse"];
export type EarningsEvent = components["schemas"]["EarningsEventResponse"];
export type InstrumentDQAnomaly = components["schemas"]["InstrumentDQAnomalyResponse"];
export type FundamentalDisclosureRows = components["schemas"]["DisclosureRowsResponse"];

export interface RiskProfileRequest {
	readonly windowDays?: number | undefined;
	readonly asOfDate?: string | undefined;
	readonly phase?: QueryClockPhase | undefined;
}

export interface FundamentalIndicatorsRequest {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string | undefined;
	readonly allowExperimentalData?: boolean | undefined;
}

export interface FinancialIndicatorViewModel {
	readonly key: string;
	readonly endDate: string;
	readonly annDate: string;
	/** Decimal fraction (0.148 = 14.80%). */
	readonly roe: number | null;
	/** Decimal fraction (0.425 = 42.50%). */
	readonly grossMargin: number | null;
	/** Decimal fraction (0.086 = 8.60%). */
	readonly revenueYoy: number | null;
	/** Decimal fraction (0.112 = 11.20%). */
	readonly netProfitYoy: number | null;
	/** CNY amount. */
	readonly profitDedt: number | null;
	/** CNY amount. */
	readonly fcff: number | null;
}

function readFirstValue(row: Record<string, unknown>, keys: readonly string[]): unknown {
	for (const key of keys) {
		const val = row[key];
		if (val !== undefined && val !== null) return val;
	}
	return null;
}

function toFiniteNumber(value: unknown): number | null {
	if (typeof value === "number" && Number.isFinite(value)) return value;
	if (typeof value === "string" && value.trim().length > 0) {
		const parsed = Number(value);
		return Number.isFinite(parsed) ? parsed : null;
	}
	return null;
}

function toIsoDateStr(value: unknown): string {
	return typeof value === "string" && value.trim().length >= 10 ? value.trim().slice(0, 10) : "—";
}

/**
 * Adapt raw PIT `equity_financial_ttm` rows into typed view models:
 * - Enforces `PRE_OPEN(D)` disclosure visibility (`f_ann_date < D`, keeping weekend filings visible
 *   at `PRE_OPEN(Mon)` while hiding `POST_CLOSE(Mon)` filings fail-closed).
 * - Sorts descending by `endDate` (tie-break `annDate` desc) so newest quarters stay first.
 */
export function adaptFinancialIndicators(
	rawRows: readonly Record<string, unknown>[] | undefined,
	clock?: { readonly mode: "live" | "historical"; readonly asOfDate: string | null; readonly phase: QueryClockPhase },
): readonly FinancialIndicatorViewModel[] {
	if (!rawRows || rawRows.length === 0) return [];
	const preOpenCutoff =
		clock && clock.mode === "historical" && clock.phase === "PRE_OPEN" && clock.asOfDate ? clock.asOfDate : null;

	const adapted: FinancialIndicatorViewModel[] = [];
	for (const row of rawRows) {
		const endDate = toIsoDateStr(readFirstValue(row, ["period_end_date", "end_date", "report_date"]));
		const annDate = toIsoDateStr(
			readFirstValue(row, ["first_ann_date", "f_ann_date", "ann_date", "knowledge_date", "available_date"]),
		);
		if (preOpenCutoff) {
			// Fail closed: during PRE_OPEN(D), require a known filing date strictly before D.
			if (annDate === "—" || annDate >= preOpenCutoff) continue;
		}
		const roe = toFiniteNumber(readFirstValue(row, ["roe_ttm", "roe", "roe_q", "roe_dt"]));
		const grossMargin = toFiniteNumber(readFirstValue(row, ["gross_margin", "grossprofit_margin"]));
		const revenueYoy = toFiniteNumber(readFirstValue(row, ["revenue_yoy_q", "or_yoy"]));
		const netProfitYoy = toFiniteNumber(
			readFirstValue(row, ["net_profit_yoy_q", "netprofit_yoy", "q_profit_yoy", "dt_netprofit_yoy"]),
		);
		const profitDedt = toFiniteNumber(
			readFirstValue(row, [
				"deducted_net_profit_ttm",
				"deducted_net_profit_q",
				"profit_dedt_ttm",
				"profit_dedt_q",
				"profit_dedt",
				"net_profit_dedt",
			]),
		);
		const fcff = toFiniteNumber(readFirstValue(row, ["fcff_ttm", "fcff_q", "fcff"]));
		adapted.push({
			key: `${endDate}-${annDate}-${profitDedt ?? roe ?? fcff ?? "na"}`,
			endDate,
			annDate,
			roe,
			grossMargin,
			revenueYoy,
			netProfitYoy,
			profitDedt,
			fcff,
		});
	}

	return adapted.sort((left, right) => {
		const byEnd = right.endDate.localeCompare(left.endDate);
		if (byEnd !== 0) return byEnd;
		return right.annDate.localeCompare(left.annDate);
	});
}

export async function fetchInstrumentRiskProfile(
	value: string,
	request: RiskProfileRequest = {},
): Promise<InstrumentRiskProfile> {
	const instrumentId = parseInstrumentId(value);
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	return apiClient.get("/api/v1/instruments/{instrument_id}/risk-profile", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				...(request.windowDays !== undefined ? { window_days: request.windowDays } : {}),
				...clockQuery,
			},
		},
	});
}

export async function fetchInstrumentIndicators(
	value: string,
	request: FundamentalIndicatorsRequest,
): Promise<FundamentalDisclosureRows> {
	const instrumentId = parseInstrumentId(value);
	return apiClient.get("/api/v1/instruments/{instrument_id}/fundamentals", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				start_date: request.startDate,
				end_date: request.endDate,
				...(request.asOfDate ? { as_of_date: request.asOfDate } : {}),
				allow_experimental_data: request.allowExperimentalData ?? true,
			},
		},
	});
}
