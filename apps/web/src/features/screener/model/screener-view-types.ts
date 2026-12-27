import type { ScreenerChangeItemResponse } from "../api/screener";
export interface ScreenerManualAccountOption {
	readonly accountId: string;
	readonly accountName: string;
}

export type ScreenerChangeFilter = "all" | "added" | "exited";
export type ScreenerViewTab = "changes" | "run";

/** A missing membership today has only the latest available comparison close. */
export function comparisonPriceDate(row: ScreenerChangeItemResponse): string | null {
	if (row.sources.some((source) => source.change_kind === "added" || source.rank != null)) return null;
	return (
		row.sources
			.map((s) => s.comparison_date)
			.sort()
			.at(-1) ?? null
	);
}
