import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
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

export async function fetchInstrumentRiskProfile(
	value: string,
	request: RiskProfileRequest = {},
): Promise<InstrumentRiskProfile> {
	const instrumentId = parseInstrumentId(value);
	const hasDate = request.asOfDate !== undefined;
	const hasPhase = request.phase !== undefined;
	if (hasDate !== hasPhase) {
		throw new Error("QueryClock asOfDate 与 phase 必须成对提供");
	}
	return apiClient.get("/api/v1/metadata/instruments/{instrument_id}/risk-profile", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				...(request.windowDays !== undefined ? { window_days: request.windowDays } : {}),
				...(request.asOfDate && request.phase ? { as_of_date: request.asOfDate, phase: request.phase } : {}),
			},
		},
	});
}

export async function fetchInstrumentIndicators(
	value: string,
	request: FundamentalIndicatorsRequest,
): Promise<FundamentalDisclosureRows> {
	const instrumentId = parseInstrumentId(value);
	return apiClient.get("/api/v1/fundamental/indicators", {
		params: {
			query: {
				instrument_id: instrumentId,
				start_date: request.startDate,
				end_date: request.endDate,
				...(request.asOfDate ? { as_of_date: request.asOfDate } : {}),
				allow_experimental_data: request.allowExperimentalData ?? true,
			},
		},
	});
}
