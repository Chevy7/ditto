export interface InstrumentFallbackLabels {
	readonly tsCode: string;
	readonly name: string;
}

/**
 * Labels for an instrument whose master row is missing from the caller's data.
 * A `null` code means the caller looked the id up and the master has no row; an
 * omitted code means the caller has no code column and asserts nothing. The id
 * shows once, as the code, and never again as the name.
 */
export function instrumentFallbackLabels(
	instrumentId: number,
	tsCode?: string | null | undefined,
): InstrumentFallbackLabels {
	if (tsCode) return { tsCode, name: "名称缺失" };
	return tsCode === null
		? { tsCode: `#${instrumentId}`, name: "未登记标的" }
		: { tsCode: `#${instrumentId}`, name: "标的" };
}

/** One readable label: the code when it is known, else the bare id (asserting nothing about registration). */
export function instrumentDisplayLabel(instrumentId: number, tsCode?: string | null | undefined): string {
	return tsCode ?? `标的 #${instrumentId}`;
}
