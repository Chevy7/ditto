import { cn } from "@/lib/utils";

export interface FormattedFigureProps {
	/** Numeric value to format. Null/NaN renders an honest em-dash. */
	readonly value: number | null | undefined;
	/** Currency symbol prefix (e.g. `"¥"`). */
	readonly currency?: string;
	/** Number of decimal digits (default `2`). */
	readonly decimals?: number;
	/** Show explicit `+` / `−` sign. */
	readonly signed?: boolean;
	/** Optional suffix (e.g. `"%"`). */
	readonly suffix?: string;
	/** Typography tier: `lg` = `.ditto-figure` (34px), `md` = `.ditto-figure-md` (25px). */
	readonly size?: "lg" | "md";
	/** Optional semantic tone class override. */
	readonly className?: string;
	readonly testId?: string;
}

/**
 * V15 Swiss optical financial figure:
 * Renders primary (`34px`) or secondary (`25px`) Tabular Sans figures with `.num-currency` (`0.54em`)
 * and `.num-decimal` (`0.56em`) optical de-emphasis.
 */
export function FormattedFigure({
	value,
	currency,
	decimals = 2,
	signed = false,
	suffix,
	size = "lg",
	className,
	testId,
}: FormattedFigureProps) {
	const baseClass = size === "lg" ? "ditto-figure" : "ditto-figure-md";

	if (value === null || value === undefined || !Number.isFinite(value)) {
		return (
			<span data-testid={testId} className={cn(baseClass, "text-(--text-tertiary)", className)}>
				—
			</span>
		);
	}

	const isNegative = value < 0;
	const absVal = Math.abs(value);
	const signStr = isNegative ? "−" : signed && value > 0 ? "+" : "";
	const formatted = absVal.toLocaleString("en-US", {
		minimumFractionDigits: decimals,
		maximumFractionDigits: decimals,
	});
	const dotIndex = formatted.indexOf(".");
	const intPart = dotIndex >= 0 ? formatted.slice(0, dotIndex) : formatted;
	const fracPart = dotIndex >= 0 ? formatted.slice(dotIndex) : "";

	return (
		<span data-slot="formatted-figure" data-testid={testId} className={cn(baseClass, className)}>
			{signStr && <span className="num-currency">{signStr}</span>}
			{currency && <span className="num-currency">{currency}</span>}
			<span>{intPart}</span>
			{fracPart && <span className="num-decimal">{fracPart}</span>}
			{suffix && <span className="num-decimal">{suffix}</span>}
		</span>
	);
}
