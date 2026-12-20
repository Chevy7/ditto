import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { parseInstrumentId } from "./instrument-workspace";

export type IndicatorSeriesResponse = components["schemas"]["IndicatorSeriesResponse"];
export type EtfNavResponse = components["schemas"]["EtfNavResponse"];
export type OverlayKind = "ma" | "donchian" | "macd" | "rsi" | "atr";
export type BarAdjustment = components["schemas"]["Adjustment"];

export type EtfNavRange = {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string;
	readonly phase?: QueryClockPhase;
};

export type IndicatorSeriesRange = {
	readonly startDate: string;
	readonly endDate: string;
	readonly adjustment: BarAdjustment;
	readonly allowExperimental: boolean;
	readonly indicators: readonly OverlayKind[];
};

export async function fetchIndicatorSeries(
	value: string,
	range: IndicatorSeriesRange,
): Promise<IndicatorSeriesResponse> {
	const instrumentId = parseInstrumentId(value);
	return apiClient.get("/api/v1/instruments/{instrument_id}/indicator-series", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				adjustment: range.adjustment,
				allow_experimental_data: range.allowExperimental,
				start_date: range.startDate,
				end_date: range.endDate,
				ma_windows: [5, 20, 60],
				indicators: [...range.indicators],
			},
		},
	});
}

export async function fetchEtfNav(value: string, range: EtfNavRange): Promise<EtfNavResponse> {
	const instrumentId = parseInstrumentId(value);
	if ((range.asOfDate !== undefined) !== (range.phase !== undefined)) {
		throw new Error("QueryClock asOfDate 与 phase 必须成对提供");
	}
	return apiClient.get("/api/v1/instruments/{instrument_id}/etf-nav", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				start_date: range.startDate,
				end_date: range.endDate,
				...(range.asOfDate && range.phase ? { as_of_date: range.asOfDate, phase: range.phase } : {}),
			},
		},
	});
}
