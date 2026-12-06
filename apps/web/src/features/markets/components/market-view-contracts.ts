import type { MarketCalendarStatus, MarketContext } from "../api/market-evidence";

/** Query state supplied by an app workflow to a Markets-owned view. */
export interface MarketQueryResult<T> {
	readonly data: T | undefined;
	readonly isError: boolean;
	readonly isLoading: boolean;
	readonly refetch: () => unknown;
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

/** Calendar dataset ingestion status projection rendered by the calendar page. */
export type { MarketCalendarStatus } from "../api/market-evidence";

/**
 * 最新可见行情快照（最近一根日 K 收盘与对前一根的涨跌），由 workflow 从
 * 既有行情合同装配；markets 能力只渲染，不重算金融口径。
 */
export interface MarketQuoteSnapshot {
	readonly change: number | null;
	readonly changePercent: number | null;
	readonly close: number;
	readonly tradeDate: string;
}

/** 自选行情解析由 workflow 注入（markets 能力不依赖 instruments 能力）。 */
/** 名称/代码检索由 workflow 注入（按 offset 分页），markets 能力不依赖 instruments 能力。 */
export type WatchlistSearchFn = (term: string, offset: number) => Promise<MarketCatalog>;
/** 自选对象按精确身份解析（现有单对象解析），由 workflow 注入。 */
export type WatchlistEntryFn = (instrumentId: number) => Promise<MarketCatalogInstrument>;

export type WatchlistQuoteFn = (instrumentId: number, anchorDate: string) => Promise<MarketQuoteSnapshot | null>;

export type MarketCatalogQuery = MarketQueryResult<MarketCatalog>;
export type MarketCalendarStatusQuery = MarketQueryResult<MarketCalendarStatus>;
export type MarketObservationQuery = MarketQueryResult<string | null>;
export type MarketContextQuery = MarketQueryResult<MarketContext>;
