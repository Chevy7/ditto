import { cn } from "@/lib/utils";

export interface ContributionBarProps {
	/** Signed contribution value (positive extends right, negative extends left). */
	readonly value: number;
	/** Symmetric maximum absolute magnitude across the peer table rows. */
	readonly maxAbsValue: number;
	/** Accessible label describing the bar. */
	readonly label: string;
	readonly className?: string;
}

/**
 * Center-zero directional holding contribution bar.
 *
 * Strictly uses Market semantic colors (`--chart-series-up` right, `--chart-series-down` left)
 * at restrained opacity so positive contributions never misuse brand mineral blue and
 * automatically respect `[data-market-region="intl"]`.
 */
export function ContributionBar({ value, maxAbsValue, label, className }: ContributionBarProps) {
	const safeMax = Number.isFinite(maxAbsValue) && maxAbsValue > 0 ? maxAbsValue : 0;
	const safeVal = Number.isFinite(value) ? value : 0;
	const halfWidthPct = safeMax > 0 ? Math.min(50, (Math.abs(safeVal) / safeMax) * 50) : 0;
	const direction = safeVal > 0 ? "positive" : safeVal < 0 ? "negative" : "flat";

	return (
		<div
			role="img"
			aria-label={label}
			data-slot="contribution-bar"
			className={cn(
				"relative h-3.5 w-full min-w-24 overflow-hidden rounded-(--radius-sm) bg-(--color-surface-strip)",
				className,
			)}
		>
			<div
				data-testid="contribution-bar-axis"
				aria-hidden="true"
				className="absolute inset-y-0 left-1/2 w-px bg-(--chart-zero-line)"
			/>
			{direction === "positive" && halfWidthPct > 0 && (
				<div
					data-testid="contribution-bar-fill"
					data-direction="positive"
					className="absolute inset-y-0.5 rounded-r-(--radius-sm) bg-(--chart-series-up) opacity-70"
					style={{ left: "50%", width: `${halfWidthPct}%` }}
				/>
			)}
			{direction === "negative" && halfWidthPct > 0 && (
				<div
					data-testid="contribution-bar-fill"
					data-direction="negative"
					className="absolute inset-y-0.5 rounded-l-(--radius-sm) bg-(--chart-series-down) opacity-70"
					style={{ right: "50%", width: `${halfWidthPct}%` }}
				/>
			)}
		</div>
	);
}
