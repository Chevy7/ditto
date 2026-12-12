import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";

export type MacroQuadrantsResponse = components["schemas"]["MacroQuadrantsResponse"];
export type IndustryHeatmapResponse = components["schemas"]["IndustryHeatmapResponse"];
export type IndustryHeatmapGroupResponse = components["schemas"]["IndustryHeatmapGroupResponse"];
export type IndustryHeatmapConstituentResponse = components["schemas"]["IndustryHeatmapConstituentResponse"];
export type ETFRotationResponse = components["schemas"]["ETFRotationResponse"];
export type ETFRotationGroupResponse = components["schemas"]["ETFRotationGroupResponse"];
export type ETFRotationItemResponse = components["schemas"]["ETFRotationItemResponse"];

export type EtfBucketKey = ETFRotationGroupResponse["asset_class_group"];
export type HeatmapStatusKey = IndustryHeatmapConstituentResponse["status"];

export const ETF_BUCKET_LABELS: Readonly<Record<EtfBucketKey, string>> = {
	broad_index: "宽基",
	sector_theme: "行业主题",
	dividend: "红利",
	bond: "债券",
	gold_commodity: "黄金商品",
	cross_border_qdii: "跨境 QDII",
};

export const HEATMAP_STATUS_LABELS: Readonly<Record<HeatmapStatusKey, string>> = {
	active: "正常",
	flat_zero: "0.00% 平盘",
	suspended: "停牌",
	unclassified: "未归类",
	missing_quote: "缺值",
};

export interface MarketsClockRequest {
	readonly asOfDate?: string | undefined;
	readonly phase?: QueryClockPhase | undefined;
}

export interface MacroQuadrantsRequest extends MarketsClockRequest {
	readonly lookbackYears?: number | undefined;
}

function buildClockQuery(request: MarketsClockRequest): { as_of_date?: string; phase?: QueryClockPhase } {
	const hasDate = request.asOfDate !== undefined;
	const hasPhase = request.phase !== undefined;
	if (hasDate !== hasPhase) {
		throw new Error("QueryClock asOfDate 与 phase 必须成对提供");
	}
	if (request.asOfDate && request.phase) {
		return { as_of_date: request.asOfDate, phase: request.phase };
	}
	return {};
}

export async function fetchMacroQuadrants(request: MacroQuadrantsRequest = {}): Promise<MacroQuadrantsResponse> {
	const clockQuery = buildClockQuery(request);
	return apiClient.get("/api/v1/markets/macro-quadrants", {
		params: {
			query: {
				...clockQuery,
				...(request.lookbackYears !== undefined ? { lookback_years: request.lookbackYears } : {}),
			},
		},
	});
}

export async function fetchIndustryHeatmap(request: MarketsClockRequest = {}): Promise<IndustryHeatmapResponse> {
	const clockQuery = buildClockQuery(request);
	return apiClient.get("/api/v1/markets/industry-heatmap", {
		params: { query: clockQuery },
	});
}

export async function fetchEtfRotation(request: MarketsClockRequest = {}): Promise<ETFRotationResponse> {
	const clockQuery = buildClockQuery(request);
	return apiClient.get("/api/v1/markets/etf-rotation", {
		params: { query: clockQuery },
	});
}
