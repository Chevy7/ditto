/**
 * Authoritative instrument price tick precision helper (C4.3).
 *
 * Uses backend-provided `Instrument.price_increment` whenever available
 * (e.g. stock `0.01`, ETF/CB/repo `0.001`), falling back cleanly to canonical
 * asset-class defaults when fixtures omit the wire field.
 */

export interface PricePrecisionSpec {
	readonly minMove: number;
	readonly precision: number;
	/** Derivative readouts (e.g. VWAP) display one extra significant decimal digit. */
	readonly derivativePrecision: number;
}

const DEFAULT_MIN_MOVE_BY_ASSET_CLASS: Readonly<Record<string, number>> = {
	etf: 0.001,
	cb: 0.001,
	repo: 0.001,
	futures: 0.2,
	index: 0.01,
	stock: 0.01,
};

function decimalsFromMinMove(minMove: number): number {
	const raw = String(minMove);
	if (raw.includes("e-") || raw.includes("E-")) {
		const parts = raw.split(/e-/iu);
		const exp = Number.parseInt(parts[1] ?? "2", 10);
		return Number.isFinite(exp) && exp >= 0 ? exp : 2;
	}
	const dot = raw.indexOf(".");
	return dot === -1 ? 0 : raw.length - dot - 1;
}

export function resolvePricePrecision(input?: {
	readonly priceIncrement?: string | number | null | undefined;
	readonly assetClass?: string | null | undefined;
}): PricePrecisionSpec {
	let minMove: number | undefined;
	const rawInc = input?.priceIncrement;
	if (rawInc !== undefined && rawInc !== null && rawInc !== "") {
		const parsed = typeof rawInc === "number" ? rawInc : Number.parseFloat(String(rawInc));
		if (Number.isFinite(parsed) && parsed > 0) {
			minMove = parsed;
		}
	}
	if (minMove === undefined) {
		const normClass = (input?.assetClass ?? "").trim().toLowerCase();
		minMove = DEFAULT_MIN_MOVE_BY_ASSET_CLASS[normClass] ?? 0.01;
	}
	const precision = decimalsFromMinMove(minMove);
	return {
		minMove,
		precision,
		derivativePrecision: precision + 1,
	};
}

export function formatTickPrice(
	value: number | null | undefined,
	spec: PricePrecisionSpec,
	options?: { readonly derivative?: boolean; readonly fallback?: string },
): string {
	if (value === null || value === undefined || !Number.isFinite(value)) {
		return options?.fallback ?? "—";
	}
	return value.toFixed(options?.derivative ? spec.derivativePrecision : spec.precision);
}
