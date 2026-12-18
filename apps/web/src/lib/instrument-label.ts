export interface InstrumentFallbackLabels {
	readonly tsCode: string;
	readonly name: string;
}

/**
 * Labels for an instrument the caller could not name by code. `null` is a lookup that found
 * no master row; an omitted code means the caller has no code column and asserts nothing.
 * The id shows once, as the code, and never again as the name.
 */
export function instrumentFallbackLabels(
	instrumentId: number,
	tsCode?: string | null | undefined,
): InstrumentFallbackLabels {
	if (tsCode) return { tsCode, name: "名称缺失" };
	return { tsCode: `#${instrumentId}`, name: tsCode === null ? "未登记标的" : "标的" };
}

/**
 * One readable label for a row that may carry no code: the code when present, else the bare
 * id. It never calls an instrument unregistered, because a row without a code is not a lookup.
 */
export function instrumentDisplayLabel(instrumentId: number, tsCode?: string | null | undefined): string {
	return tsCode || `标的 #${instrumentId}`;
}
