import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";

export type InstrumentIdentity = components["schemas"]["Instrument"];
export type InstrumentChart = components["schemas"]["MarketChartResponse"];
export type InstrumentBar = components["schemas"]["MarketChartBarResponse"];
export type BarAdjustment = components["schemas"]["Adjustment"];

export type InstrumentBarRange = {
	readonly startDate: string;
	readonly endDate: string;
	readonly adjustment: BarAdjustment;
	readonly allowExperimental: boolean;
	readonly period: "daily" | "weekly" | "monthly";
	readonly asOf?: string;
	readonly asOfDate?: string;
	readonly phase?: QueryClockPhase;
};

export function parseInstrumentId(value: string): number {
	const instrumentId = Number(value);
	if (!Number.isInteger(instrumentId) || instrumentId <= 0) {
		throw new Error("标的 ID 必须是正整数");
	}
	return instrumentId;
}

export function fetchInstrumentIdentity(value: string, signal?: AbortSignal): Promise<InstrumentIdentity> {
	const instrumentId = parseInstrumentId(value);
	return apiClient.get("/api/v1/metadata/instruments/{instrument_id}", {
		params: { path: { instrument_id: instrumentId } },
		...(signal ? { signal } : {}),
	});
}

export async function fetchInstrumentBars(
	value: string,
	range: InstrumentBarRange,
	signal?: AbortSignal,
): Promise<InstrumentChart> {
	const instrumentId = parseInstrumentId(value);
	if (!range.startDate || !range.endDate || range.startDate > range.endDate) {
		throw new Error("行情查询日期范围无效");
	}
	const hasClockDate = range.asOfDate !== undefined;
	const hasClockPhase = range.phase !== undefined;
	if (hasClockDate !== hasClockPhase) {
		throw new Error("QueryClock asOfDate 与 phase 必须成对提供");
	}

	return apiClient.post("/api/v1/market/chart", {
		body: {
			adjustment: range.adjustment,
			allow_experimental_data: range.allowExperimental,
			end_date: range.endDate,
			instrument_id: instrumentId,
			period: range.period,
			start_date: range.startDate,
			...(range.asOf ? { as_of: range.asOf } : {}),
			...(range.asOfDate && range.phase ? { as_of_date: range.asOfDate, phase: range.phase } : {}),
		},
		...(signal ? { signal } : {}),
	});
}
