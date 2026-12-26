import type { components, operations } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type ClockModeLiteral = components["schemas"]["ClockModeLiteral"];
export type MarketSessionLiteral = components["schemas"]["MarketSessionLiteral"];
export type IntradayPeriodLiteral = components["schemas"]["IntradayPeriodLiteral"];
export type IntradayAdjustmentLiteral = components["schemas"]["IntradayAdjustmentLiteral"];
type IntradayBarsQuery = NonNullable<operations["instruments_get_intraday_bars"]["parameters"]["query"]>;
type IntradayVolumeProfileQuery = operations["instruments_get_intraday_volume_profile"]["parameters"]["query"];
export type IntradayPhase = NonNullable<IntradayBarsQuery["phase"]>;
export type IntradayOverlayLiteral = NonNullable<NonNullable<IntradayBarsQuery["overlays"]>>[number];
export type IntradayFreshnessSemanticsLiteral = components["schemas"]["IntradayFreshnessSemanticsLiteral"];

export type LiveQuotesRequest = components["schemas"]["LiveQuotesRequest"];
export type LiveQuotesResponse = components["schemas"]["LiveQuotesResponse"];
export type LiveQuoteItemResponse = components["schemas"]["LiveQuoteItemResponse"];

export type IntradayBarsRequest = Omit<IntradayBarsQuery, "overlays"> & {
	readonly instrument_id: number;
	readonly overlays?: readonly IntradayOverlayLiteral[] | undefined;
};
export type IntradayBarsResponseModel = components["schemas"]["IntradayBarsResponseModel"];
export type IntradayBarItemResponse = components["schemas"]["IntradayBarItemResponse"];
export type SessionReferenceLevelsResponse = components["schemas"]["SessionReferenceLevelsResponse"];
export type VwapBandPointResponse = components["schemas"]["VwapBandPointResponse"];
export type IntradayStructureEventsResponse = components["schemas"]["IntradayStructureEventsResponse"];
export type FairValueGapResponse = components["schemas"]["FairValueGapResponse"];
export type LiquiditySweepResponse = components["schemas"]["LiquiditySweepResponse"];
export type WyckoffVolumeEventResponse = components["schemas"]["WyckoffVolumeEventResponse"];

export type IntradayVolumeProfileRequest = IntradayVolumeProfileQuery & {
	readonly instrument_id: number;
};
export type IntradayVolumeProfileResponse = components["schemas"]["IntradayVolumeProfileResponse"];
export type SessionVolumeProfileResponse = components["schemas"]["SessionVolumeProfileResponse"];
export type VolumeProfileBinResponse = components["schemas"]["VolumeProfileBinResponse"];

export type LiveMicrostructureRequest = components["schemas"]["LiveMicrostructureRequest"];
export type LiveMicrostructureResponse = components["schemas"]["LiveMicrostructureResponse"];
export type LiveMicrostructureItemResponse = components["schemas"]["LiveMicrostructureItemResponse"];
export type DepthLevelResponse = components["schemas"]["DepthLevelResponse"];

export type LivePulseResponse = components["schemas"]["LivePulseResponse"];

const SHANGHAI_OFFSET_MS = 8 * 60 * 60 * 1000;

/**
 * Deterministic client-side A-share trading session check in Asia/Shanghai (UTC+8).
 * Used to short-circuit live polling with ZERO network calls when closed or historical.
 */
export function detectAshareMarketSession(
	clockMode: ClockModeLiteral,
	nowMs: number = Date.now(),
): MarketSessionLiteral {
	if (clockMode === "historical") return "HISTORICAL";
	const shanghai = new Date(nowMs + SHANGHAI_OFFSET_MS);
	const weekday = shanghai.getUTCDay();
	if (weekday === 0 || weekday === 6) return "CLOSED";
	const minutes = shanghai.getUTCHours() * 60 + shanghai.getUTCMinutes();
	if (minutes >= 9 * 60 + 15 && minutes <= 9 * 60 + 29) return "PRE_OPEN";
	if ((minutes >= 9 * 60 + 30 && minutes <= 11 * 60 + 30) || (minutes >= 13 * 60 && minutes <= 15 * 60)) {
		return "LIVE";
	}
	if (minutes > 11 * 60 + 30 && minutes < 13 * 60) return "LUNCH_BREAK";
	return "CLOSED";
}

export function isTradingSessionActive(session: MarketSessionLiteral): boolean {
	return session === "PRE_OPEN" || session === "LIVE";
}

export const intradayQueryKeys = {
	all: ["intraday"] as const,
	liveQuotes: (instrumentIds: readonly number[], clockMode: ClockModeLiteral, asOfDate: string | null) =>
		[...intradayQueryKeys.all, "live-quotes", clockMode, asOfDate ?? "", instrumentIds.length] as const,
	liveQuotesExact: (instrumentIds: readonly number[], clockMode: ClockModeLiteral, asOfDate: string | null) =>
		[
			...intradayQueryKeys.all,
			"live-quotes",
			clockMode,
			asOfDate ?? "",
			[...instrumentIds].sort((a, b) => a - b),
		] as const,
	intradayBars: (params: {
		readonly instrumentId: number;
		readonly period: IntradayPeriodLiteral;
		readonly adjustment: IntradayAdjustmentLiteral;
		readonly clockMode: ClockModeLiteral;
		readonly asOfDate: string | null;
		readonly phase: IntradayPhase;
		readonly lookbackDays: number;
		readonly overlays: readonly IntradayOverlayLiteral[];
	}) =>
		[
			...intradayQueryKeys.all,
			"bars",
			params.instrumentId,
			params.period,
			params.adjustment,
			`${params.clockMode}:${params.asOfDate ?? ""}:${params.phase}:${params.lookbackDays}`,
			[...params.overlays].sort().join(","),
		] as const,
	volumeProfile: ({
		keyInstrumentId,
		tradeDate,
		asOfDate,
		phase,
		numBins = 32,
	}: {
		keyInstrumentId: number;
		tradeDate: string;
		asOfDate: string | null;
		phase: IntradayPhase;
		numBins?: number | undefined;
	}) =>
		[
			...intradayQueryKeys.all,
			"volume-profile",
			keyInstrumentId,
			`${tradeDate}:${asOfDate ?? ""}:${phase}:${numBins}`,
		] as const,
	microstructure: (instrumentIds: readonly number[], clockMode: ClockModeLiteral, asOfDate: string | null) =>
		[
			...intradayQueryKeys.all,
			"microstructure",
			`${clockMode}:${asOfDate ?? ""}`,
			[...instrumentIds].sort((a, b) => a - b),
		] as const,
	livePulse: (clockMode: ClockModeLiteral, asOfDate: string | null) =>
		[...intradayQueryKeys.all, "live-pulse", `${clockMode}:${asOfDate ?? ""}`] as const,
};

export function fetchLiveQuotes(request: LiveQuotesRequest, signal?: AbortSignal): Promise<LiveQuotesResponse> {
	return apiClient.post("/api/v1/markets/live/quotes", {
		body: request,
		...(signal ? { signal } : {}),
	});
}

export function fetchIntradayBars(
	request: IntradayBarsRequest,
	signal?: AbortSignal,
): Promise<IntradayBarsResponseModel> {
	return apiClient.get("/api/v1/instruments/{instrument_id}/intraday/bars", {
		params: {
			path: { instrument_id: request.instrument_id },
			query: {
				...(request.period !== undefined ? { period: request.period } : {}),
				...(request.adjustment !== undefined ? { adjustment: request.adjustment } : {}),
				...(request.as_of_date !== undefined ? { as_of_date: request.as_of_date } : {}),
				...(request.phase !== undefined ? { phase: request.phase } : {}),
				...(request.clock_mode !== undefined ? { clock_mode: request.clock_mode } : {}),
				...(request.lookback_days !== undefined ? { lookback_days: request.lookback_days } : {}),
				...(request.overlays !== undefined ? { overlays: [...request.overlays] } : {}),
				...(request.refresh !== undefined ? { refresh: request.refresh } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}

export function fetchIntradayVolumeProfile(
	request: IntradayVolumeProfileRequest,
	signal?: AbortSignal,
): Promise<IntradayVolumeProfileResponse> {
	return apiClient.get("/api/v1/instruments/{instrument_id}/intraday/volume-profile", {
		params: {
			path: { instrument_id: request.instrument_id },
			query: {
				trade_date: request.trade_date,
				...(request.num_bins !== undefined ? { num_bins: request.num_bins } : {}),
				...(request.as_of_date !== undefined ? { as_of_date: request.as_of_date } : {}),
				...(request.phase !== undefined ? { phase: request.phase } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}

export function fetchLiveMicrostructure(
	request: LiveMicrostructureRequest,
	signal?: AbortSignal,
): Promise<LiveMicrostructureResponse> {
	return apiClient.post("/api/v1/markets/live/microstructure", {
		body: request,
		...(signal ? { signal } : {}),
	});
}

export function fetchTodayLivePulse(
	params?: { readonly clock_mode?: ClockModeLiteral; readonly as_of_date?: string | null },
	signal?: AbortSignal,
): Promise<LivePulseResponse> {
	return apiClient.get("/api/v1/today/live-pulse", {
		...(params
			? {
					params: {
						query: {
							...(params.clock_mode ? { clock_mode: params.clock_mode } : {}),
							...(params.as_of_date !== undefined ? { as_of_date: params.as_of_date } : {}),
						},
					},
				}
			: {}),
		...(signal ? { signal } : {}),
	});
}
