/**
 * Shared financial formatting and QueryClock parameter helpers.
 *
 * All ratios/percentages in Data Layer v2 are stored as decimals (0.148 = 14.80%).
 * All currency amounts are denominated in CNY unless explicitly suffixed.
 */

export interface QueryClockPairInput {
	readonly asOfDate?: string | null;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | null;
}

export function assertQueryClockPair(input?: QueryClockPairInput): {
	readonly as_of_date?: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE";
} {
	const hasDate = Boolean(input?.asOfDate);
	const hasPhase = Boolean(input?.phase);
	if (hasDate !== hasPhase) {
		throw new Error("QueryClock as_of_date and phase must be supplied together");
	}
	if (hasDate && hasPhase && input?.asOfDate && input.phase) {
		return { as_of_date: input.asOfDate, phase: input.phase };
	}
	return {};
}

export function shanghaiTodayIso(): string {
	const now = new Date(Date.now() + 8 * 60 * 60 * 1000);
	return now.toISOString().slice(0, 10);
}

/** Pad to the venue tick without moving theoretical stops (e.g. 83.125). */
export function formatLevelPrice(value: number, digits: number): string {
	if (!Number.isFinite(value)) return "—";
	const padded = value.toFixed(digits);
	return Number(padded) === value ? padded : String(value);
}

/** Format decimal ratio (0.148 -> "14.80%") without leading plus sign. */
export function formatPct(ratio: number | null | undefined, digits = 2): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
	return `${(ratio * 100).toFixed(digits)}%`;
}

const disclosurePercent = new Intl.NumberFormat("zh-CN", {
	style: "percent",
	minimumFractionDigits: 2,
	maximumFractionDigits: 6,
});

/** Retain source precision near thresholds such as a 4.9999% unlock. */
export function formatDisclosurePct(ratio: number | null | undefined): string {
	return ratio == null || !Number.isFinite(ratio) ? "—" : disclosurePercent.format(ratio);
}

/** Format decimal ratio (0.148 -> "+14.80%", -0.05 -> "−5.00%"). */
export function formatSignedPct(ratio: number | null | undefined, digits = 2): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
	const pct = ratio * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(digits)}%`;
}

/** Format decimal ratio for columns already headed "(%)" (0.148 -> "14.80"). */
export function formatDecimalPctNumber(ratio: number | null | undefined, digits = 2): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
	return (ratio * 100).toFixed(digits);
}

/** Format unsigned CNY amount (no leading "+"). */
export function formatCnyCompact(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const abs = Math.abs(value);
	const sign = value < 0 ? "−" : "";
	if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿`;
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${Math.round(abs)}`;
}

/** Format signed CNY net flow ("+1.23亿", "−45.2万"). */
export function formatSignedCnyFlow(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const abs = Math.abs(value);
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿`;
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${Math.round(abs)}`;
}

/** Semantic Market Up/Down text color class (never uses blue for positive). */
export function pctDirectionClass(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value) || value === 0) {
		return "text-(--color-foreground-secondary)";
	}
	return value > 0 ? "text-(--color-market-up)" : "text-(--color-market-down)";
}

export interface CurrencyDisplayParts {
	readonly sign: string;
	readonly integer: string;
	readonly decimal: string;
}

/**
 * Split a numeric currency/price readout into integer and fractional parts
 * for V15 `.num-currency` / `.num-decimal` institutional hierarchy rendering.
 */
export function splitCurrencyParts(
	value: number,
	options?: { readonly signed?: boolean; readonly digits?: number },
): CurrencyDisplayParts {
	const signed = options?.signed ?? false;
	const digits = options?.digits ?? 2;
	if (!Number.isFinite(value)) {
		return { sign: "", integer: "—", decimal: "" };
	}
	const sign = value < 0 ? "−" : signed && value > 0 ? "+" : "";
	const formatted = Math.abs(value).toLocaleString("en-US", {
		minimumFractionDigits: digits,
		maximumFractionDigits: digits,
	});
	const dotIdx = formatted.indexOf(".");
	if (dotIdx < 0) {
		return { sign, integer: formatted, decimal: "" };
	}
	return {
		sign,
		integer: formatted.slice(0, dotIdx),
		decimal: formatted.slice(dotIdx),
	};
}
