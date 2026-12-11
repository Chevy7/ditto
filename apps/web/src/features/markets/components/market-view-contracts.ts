import type { MarketCalendarStatus, MarketContext } from "../api/market-evidence";

/** Query state supplied by an app workflow to a Markets-owned view. */
export interface MarketQueryResult<T> {
	readonly data: T | undefined;
	readonly isError: boolean;
	readonly isLoading: boolean;
	readonly refetch: () => unknown;
}

/** Independent latest publishable dates by asset class (local-129). */
export interface MarketAssetLatestDates {
	readonly stock: string | null;
	readonly etf: string | null;
	readonly commonDate: string | null;
}

/** Format independent A-share and ETF latest dates without blocking on mismatch. */
export function observationDatesLabel(
	dates: MarketAssetLatestDates | null | undefined,
	isError: boolean,
	isLoading: boolean,
): string {
	if (isLoading) return "解析中";
	if (isError) return "未解析";
	if (!dates) return "待核验";
	if (dates.stock && dates.etf) {
		return dates.stock === dates.etf ? dates.stock : `A股 ${dates.stock} · ETF ${dates.etf}`;
	}
	if (dates.stock) return `A股 ${dates.stock}`;
	if (dates.etf) return `ETF ${dates.etf}`;
	return "待核验";
}

/** 最近完整交易日来自 A 股与 ETF 的标准收盘基线。 */
export function observationAnchorLabel(date: string | null | undefined, isError: boolean, isLoading: boolean): string {
	if (isLoading) return "解析中";
	return isError ? "未解析" : (date ?? "待核验");
}

/** Minimal instrument projection rendered by Markets pages. */
export interface MarketCatalogInstrument {
	readonly asset_class: string;
	readonly exchange: string;
	readonly instrument_id: number;
	readonly is_active: boolean;
	readonly name: string;
	readonly ticker: string;
}

export interface MarketCatalog {
	readonly items: readonly MarketCatalogInstrument[];
	readonly total: number;
}

/** Server-side exact exchange counts across the entire filtered catalog. */
export interface MarketCatalogSummary {
	readonly total: number;
	readonly exchangeCounts: Readonly<Record<string, number>>;
}

/** Calendar dataset ingestion status projection. */
export type { MarketCalendarStatus } from "../api/market-evidence";

/**
 * 最新可见行情快照（最近一根日 K 收盘与对前一根的涨跌）。
 */
export interface MarketQuoteSnapshot {
	readonly change: number | null;
	readonly changePercent: number | null;
	readonly close: number;
	readonly tradeDate: string;
}

export type WatchlistSearchFn = (term: string, offset: number) => Promise<MarketCatalog>;
export type WatchlistEntryFn = (instrumentId: number) => Promise<MarketCatalogInstrument>;
export type WatchlistQuoteFn = (instrumentId: number, anchorDate: string) => Promise<MarketQuoteSnapshot | null>;

export type MarketCatalogQuery = MarketQueryResult<MarketCatalog>;
export type MarketCatalogSummaryQuery = MarketQueryResult<MarketCatalogSummary>;
export type MarketCalendarStatusQuery = MarketQueryResult<MarketCalendarStatus>;
export type MarketObservationQuery = MarketQueryResult<string | null>;
export type MarketObservationDatesQuery = MarketQueryResult<MarketAssetLatestDates>;
export type MarketContextQuery = MarketQueryResult<MarketContext>;
