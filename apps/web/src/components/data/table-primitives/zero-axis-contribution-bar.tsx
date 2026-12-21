import { createLinearScale } from "@/components/data/vis-primitives";
import { cn } from "@/lib/utils";

export interface ZeroAxisContributionBarProps {
	/** Signed contribution value (e.g. today PnL in CNY or percentage points). */
	readonly value: number;
	/** Shared maximum absolute magnitude across all rows in the same column. */
	readonly maxAbs: number;
	/** Optional formatted text label rendered alongside the shared-axis bar. */
	readonly label?: string;
	readonly widthPx?: number;
	readonly heightPx?: number;
	readonly className?: string;
}

/**
 * V15 Table Micro-Primitive 1: Same-column shared zero-axis contribution bar (`d3-scale` SVG).
 * Keeps positive and negative bars strictly anchored to the identical center `x = width/2` axis.
 */
export function ZeroAxisContributionBar({
	value,
	maxAbs,
	label,
	widthPx = 68,
	heightPx = 14,
	className,
}: ZeroAxisContributionBarProps) {
	const safeMax = Math.max(Math.abs(maxAbs), 1e-6);
	const clamped = Math.max(-safeMax, Math.min(safeMax, Number.isFinite(value) ? value : 0));
	const scale = createLinearScale({ domain: [-safeMax, safeMax], range: [0, widthPx], clamp: true });
	const zeroX = scale(0);
	const valX = scale(clamped);
	const barX = Math.min(zeroX, valX);
	const barW = Math.max(clamped === 0 ? 0 : 2, Math.abs(valX - zeroX));
	const isPositive = clamped > 0;
	const isNegative = clamped < 0;

	return (
		<span
			data-slot="zero-axis-contribution-bar"
			className={cn("inline-flex items-center justify-end gap-2 whitespace-nowrap", className)}
		>
			{label !== undefined && (
				<span
					className={cn(
						"font-tabular text-xs font-medium",
						isPositive ? "text-(--market-up-fg)" : isNegative ? "text-(--market-down-fg)" : "text-(--text-tertiary)",
					)}
				>
					{label}
				</span>
			)}
			<svg
				width={widthPx}
				height={heightPx}
				viewBox={`0 0 ${widthPx} ${heightPx}`}
				aria-hidden="true"
				className="shrink-0"
			>
				<rect x={0} y={4} width={widthPx} height={heightPx - 8} rx={1} fill="var(--surface-canvas)" />
				<line x1={zeroX} y1={1} x2={zeroX} y2={heightPx - 1} stroke="var(--border-strong)" strokeWidth="1" />
				{barW > 0 && (
					<rect
						x={barX}
						y={3}
						width={barW}
						height={heightPx - 6}
						rx={1}
						fill={isPositive ? "var(--market-up-fg)" : "var(--market-down-fg)"}
					/>
				)}
			</svg>
		</span>
	);
}
