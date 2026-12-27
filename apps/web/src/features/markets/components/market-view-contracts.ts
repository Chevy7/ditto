import type { MarketContext } from "../api/market-evidence";

export type MarketsViewMode = "overview" | "macro" | "industry" | "etf";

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

export type WatchlistSearchFn = (term: string, offset: number) => Promise<MarketCatalog>;
export type WatchlistEntryFn = (instrumentId: number) => Promise<MarketCatalogInstrument>;

export type MarketCatalogQuery = MarketQueryResult<MarketCatalog>;
export type MarketCatalogSummaryQuery = MarketQueryResult<MarketCatalogSummary>;
export type MarketObservationDatesQuery = MarketQueryResult<MarketAssetLatestDates>;
export type MarketContextQuery = MarketQueryResult<MarketContext>;

export function assessedRegime(context: MarketContext | undefined) {
	if (!context || context.status === "blocked") return null;
	if (
		context.regime_label === "balanced" &&
		(context.status !== "ready" ||
			context.missing_inputs?.length !== 0 ||
			!context.source_snapshot_ids?.length ||
			!Number.isFinite(context.regime_score))
	)
		return null;
	return context.regime_label;
}

export function regimeLabel(label?: MarketContext["regime_label"]): string {
	if (label === "risk_on") return "风险偏好";
	if (label === "risk_off") return "风险规避";
	if (label === "balanced") return "均衡";
	return "暂无结论";
}
