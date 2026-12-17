export interface InstrumentFallbackLabels {
	readonly tsCode: string;
	readonly name: string;
}

/**
 * Labels for an instrument whose master row is missing from the caller's data.
 * The id shows once, as the code, and never again as the name.
 */
export function instrumentFallbackLabels(
	instrumentId: number,
	tsCode?: string | null | undefined,
): InstrumentFallbackLabels {
	return tsCode ? { tsCode, name: "名称缺失" } : { tsCode: `#${instrumentId}`, name: "未登记标的" };
}

/** One readable label: the code when it is known, else the unmapped name beside its id. */
export function instrumentDisplayLabel(instrumentId: number, tsCode?: string | null | undefined): string {
	if (tsCode) return tsCode;
	const labels = instrumentFallbackLabels(instrumentId);
	return `${labels.name} ${labels.tsCode}`;
}
