import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { assertQueryClockPair } from "@/lib/format-market";

export type MacroOverviewResponse = components["schemas"]["MacroOverviewResponse"];
export type MarketProjection = IndustryHeatmapResponse["projection"];
export type MacroQuadrantsResponse = components["schemas"]["MacroQuadrantsResponse"];
export type IndustryHeatmapResponse = components["schemas"]["IndustryHeatmapResponse"];
export type IndustryHeatmapGroupResponse = components["schemas"]["IndustryHeatmapGroupResponse"];
export type IndustryHeatmapConstituentResponse = components["schemas"]["IndustryHeatmapConstituentResponse"];
export type ETFRotationResponse = components["schemas"]["ETFRotationResponse"];
export type ETFRotationGroupResponse = components["schemas"]["ETFRotationGroupResponse"];
export type ETFRotationItemResponse = components["schemas"]["ETFRotationItemResponse"];
export type ETFExcludedItemResponse = components["schemas"]["ETFExcludedItemResponse"];
export type LiveMarketOverviewResponse = components["schemas"]["LiveMarketOverviewResponse"];
export type LiveMarketGroupResponse = components["schemas"]["LiveMarketGroupResponse"];
export type LiveMarketQuoteItemResponse = components["schemas"]["LiveMarketQuoteItemResponse"];

export type ETFBucketKey = ETFRotationGroupResponse["asset_class_group"];
export type HeatmapStatusKey = IndustryHeatmapConstituentResponse["status"];
export type LiveMarketGroupKey = LiveMarketGroupResponse["group_key"];
export type LiveQuoteFreshnessState = LiveMarketQuoteItemResponse["freshness_state"];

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

async function fetchMacro(request: MacroQuadrantsRequest, projection: MarketProjection, signal?: AbortSignal) {
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	return apiClient.get("/api/v1/markets/macro-quadrants", {
		...(signal ? { signal } : {}),
		params: {
			query: {
				...clockQuery,
				projection,
				...(request.lookbackYears !== undefined ? { lookback_years: request.lookbackYears } : {}),
			},
		},
	});
}

export async function fetchMacroQuadrants(
	request: MacroQuadrantsRequest = {},
	signal?: AbortSignal,
): Promise<MacroQuadrantsResponse> {
	const data = await fetchMacro(request, "full", signal);
	if (!("q2_cn_us_spread" in data)) throw new Error("宏观数据视图不匹配，请重新加载。");
	return data;
}

export async function fetchMacroOverview(
	request: MacroQuadrantsRequest = {},
	signal?: AbortSignal,
): Promise<MacroOverviewResponse> {
	const data = await fetchMacro(request, "overview", signal);
	if (!("price_points" in data) || data.projection !== "overview") throw new Error("宏观总览视图不匹配，请重新加载。");
	return data;
}

export async function fetchIndustryHeatmap(
	request: MarketsClockRequest & { readonly projection?: MarketProjection } = {},
	signal?: AbortSignal,
): Promise<IndustryHeatmapResponse> {
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	const projection = request.projection ?? "full";
	const data = await apiClient.get("/api/v1/markets/industry-heatmap", {
		...(signal ? { signal } : {}),
		params: { query: { ...clockQuery, projection } },
	});
	if (data.projection !== projection) throw new Error("市场数据视图不匹配，请重新加载。");
	return data;
}

export async function fetchEtfRotation(
	request: MarketsClockRequest & { readonly projection?: MarketProjection } = {},
	signal?: AbortSignal,
): Promise<ETFRotationResponse> {
	const clockQuery = assertQueryClockPair({
		asOfDate: request.asOfDate ?? null,
		phase: request.phase ?? null,
	});
	const projection = request.projection ?? "full";
	const data = await apiClient.get("/api/v1/markets/etf-rotation", {
		...(signal ? { signal } : {}),
		params: { query: { ...clockQuery, projection } },
	});
	if (data.projection !== projection) throw new Error("市场数据视图不匹配，请重新加载。");
	return data;
}

export function fetchLiveMarketOverview(): Promise<LiveMarketOverviewResponse> {
	return apiClient.get("/api/v1/markets/live-overview");
}
