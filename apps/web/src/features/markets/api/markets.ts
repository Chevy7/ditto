import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { assertQueryClockPair } from "@/lib/format-market";

export type MacroQuadrantsResponse = components["schemas"]["MacroQuadrantsResponse"];
export type IndustryHeatmapResponse = components["schemas"]["IndustryHeatmapResponse"];
export type IndustryHeatmapGroupResponse = components["schemas"]["IndustryHeatmapGroupResponse"];
export type IndustryHeatmapConstituentResponse = components["schemas"]["IndustryHeatmapConstituentResponse"];
export type ETFRotationResponse = components["schemas"]["ETFRotationResponse"];
export type ETFRotationGroupResponse = components["schemas"]["ETFRotationGroupResponse"];
export type ETFRotationItemResponse = components["schemas"]["ETFRotationItemResponse"];
export type LiveMarketOverviewResponse = components["schemas"]["LiveMarketOverviewResponse"];
export type LiveMarketGroupResponse = components["schemas"]["LiveMarketGroupResponse"];
export type LiveMarketQuoteItemResponse = components["schemas"]["LiveMarketQuoteItemResponse"];

export type ETFBucketKey = ETFRotationGroupResponse["asset_class_group"];
export type HeatmapStatusKey = IndustryHeatmapConstituentResponse["status"];
export type LiveMarketGroupKey = LiveMarketGroupResponse["group_key"];
export type LiveQuoteFreshnessState = LiveMarketQuoteItemResponse["freshness_state"];

const VALID_LIVE_GROUP_KEYS = new Set<LiveMarketGroupKey>([
	"crypto",
	"us_treasury_yield",
	"precious_metal",
	"fx_and_dxy",
	"global_index",
	"us_index_futures",
]);

const VALID_LIVE_FRESHNESS_STATES = new Set<LiveQuoteFreshnessState>(["live", "delayed_10m", "stale", "market_closed"]);

export const LIVE_MARKET_GROUP_LABELS: Readonly<Record<LiveMarketGroupKey, string>> = {
	crypto: "加密核心",
	us_treasury_yield: "美债收益率",
	precious_metal: "黄金白银期现",
	fx_and_dxy: "美元指数与外汇",
	global_index: "全球核心指数",
	us_index_futures: "美股期指与 A50",
};

export const ETF_BUCKET_LABELS: Readonly<Record<ETFBucketKey, string>> = {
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

export async function fetchMacroQuadrants(request: MacroQuadrantsRequest = {}): Promise<MacroQuadrantsResponse> {
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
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
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	return apiClient.get("/api/v1/markets/industry-heatmap", {
		params: { query: clockQuery },
	});
}

export async function fetchEtfRotation(request: MarketsClockRequest = {}): Promise<ETFRotationResponse> {
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	return apiClient.get("/api/v1/markets/etf-rotation", {
		params: { query: clockQuery },
	});
}

function assertValidLiveMarketOverview(payload: LiveMarketOverviewResponse): LiveMarketOverviewResponse {
	if (typeof payload.fetched_at !== "string" || !payload.fetched_at) {
		throw new Error("Invalid live market overview payload: missing fetched_at");
	}
	for (const group of payload.groups ?? []) {
		if (!VALID_LIVE_GROUP_KEYS.has(group.group_key)) {
			throw new Error(`Invalid live market overview group_key: ${String(group.group_key)}`);
		}
		for (const item of group.items ?? []) {
			if (!VALID_LIVE_FRESHNESS_STATES.has(item.freshness_state)) {
				throw new Error(`Invalid live quote freshness_state: ${String(item.freshness_state)}`);
			}
		}
	}
	return payload;
}

export async function fetchLiveMarketOverview(): Promise<LiveMarketOverviewResponse> {
	const payload = await apiClient.get("/api/v1/markets/live-overview");
	return assertValidLiveMarketOverview(payload);
}
