import {
	LIVE_MARKET_GROUP_LABELS,
	type LiveMarketGroupKey,
	type LiveMarketGroupResponse,
	type LiveMarketOverviewResponse,
	type LiveMarketQuoteItemResponse,
	type LiveQuoteFreshnessState,
} from "../api/markets";

export type LivePairedSpreadUnit = "bps" | "points";

export interface LiveMarketQuoteViewModel {
	readonly instrumentId: number | null;
	readonly ticker: string;
	readonly name: string;
	readonly assetClass: string;
	readonly groupKey: LiveMarketGroupKey;
	readonly lastPrice: number | null;
	readonly changeAmount: number | null;
	readonly changeRate: number | null;
	readonly dayHigh: number | null;
	readonly dayLow: number | null;
	readonly quoteTime: string | null;
	readonly freshnessState: LiveQuoteFreshnessState;
	readonly sourceBadge: string;
	readonly currency: string;
	readonly isYieldRate: boolean;
	readonly pairedSpreadValue: number | null;
	readonly pairedSpreadUnit: LivePairedSpreadUnit | null;
	readonly pairedSpreadLabel: string | null;
}

export interface LiveMarketGroupViewModel {
	readonly groupKey: LiveMarketGroupKey;
	readonly title: string;
	readonly items: readonly LiveMarketQuoteViewModel[];
}

export interface LiveMarketOverviewViewModel {
	readonly fetchedAt: string;
	readonly degradedSources: readonly string[];
	readonly degradedBadges: readonly string[];
	readonly groups: readonly LiveMarketGroupViewModel[];
}

const SOURCE: Readonly<Record<string, { badge: string; label: string }>> = {
	binance_vision: { badge: "Binance", label: "Binance" },
	cnbc_batch: { badge: "CNBC", label: "CNBC" },
	eltdx: { badge: "eltdx", label: "TDX 扩展行情" },
	yahoo_chart: { badge: "Yahoo", label: "Yahoo Finance" },
};

function toQuoteViewModel(item: LiveMarketQuoteItemResponse): LiveMarketQuoteViewModel {
	return {
		instrumentId: item.instrument_id ?? null,
		ticker: item.ticker,
		name: item.name,
		assetClass: item.asset_class,
		groupKey: item.group_key,
		lastPrice: item.last_price ?? null,
		changeAmount: item.change_amount ?? null,
		changeRate: item.change_rate ?? null,
		dayHigh: item.day_high ?? null,
		dayLow: item.day_low ?? null,
		quoteTime: item.quote_time ?? null,
		freshnessState: item.freshness_state,
		sourceBadge: item.source_badge,
		currency: item.currency,
		isYieldRate: Boolean(item.is_yield_rate),
		pairedSpreadValue: item.paired_spread_bps_or_points ?? null,
		pairedSpreadUnit: item.paired_spread_unit ?? null,
		pairedSpreadLabel: item.paired_spread_label ?? null,
	};
}

function toGroupViewModel(group: LiveMarketGroupResponse): LiveMarketGroupViewModel {
	return {
		groupKey: group.group_key,
		title: group.title || LIVE_MARKET_GROUP_LABELS[group.group_key],
		items: (group.items ?? []).map(toQuoteViewModel),
	};
}

/** Map snake_case HTTP wire DTO into camelCase UI ViewModel for /markets live board. */
export function toLiveMarketOverviewViewModel(payload: LiveMarketOverviewResponse): LiveMarketOverviewViewModel {
	return {
		fetchedAt: payload.fetched_at,
		degradedSources: (payload.degraded_sources ?? []).map((src) => SOURCE[src]?.label ?? src),
		degradedBadges: (payload.degraded_sources ?? []).map((src) => SOURCE[src]?.badge ?? src),
		groups: (payload.groups ?? []).map(toGroupViewModel),
	};
}
