import { createLinearScale } from "@/components/data/vis-primitives";
import { cn } from "@/lib/utils";

export interface StopDistanceBulletProps {
	/** Distance from current price to stop-loss in % (e.g. `2.7` means `+2.7%` above stop). */
	readonly distancePct: number | null;
	/** Alert threshold in % below which the bullet highlights amber warning (default `3.0%`). */
	readonly warnThresholdPct?: number;
	/** Upper scale cap in % (default `12%`). */
	readonly maxPct?: number;
	readonly widthPx?: number;
	readonly className?: string;
}

/**
 * V15 Table Micro-Primitive 3: Compact stop-loss distance bullet gauge.
 */
export function StopDistanceBullet({
	distancePct,
	warnThresholdPct = 3.0,
	maxPct = 12,
	widthPx = 44,
	className,
}: StopDistanceBulletProps) {
	if (distancePct === null || !Number.isFinite(distancePct)) {
		return <span className={cn("font-tabular text-xs text-(--text-tertiary)", className)}>—</span>;
	}

	const scale = createLinearScale({ domain: [0, maxPct], range: [2, widthPx - 2], clamp: true });
	const warnX = scale(warnThresholdPct);
	const curX = scale(Math.max(0, distancePct));
	const isBreached = distancePct <= 0;
	const isWarn = distancePct <= warnThresholdPct;

	const toneText = isBreached
		? "text-(--status-danger-fg) font-semibold"
		: isWarn
			? "text-(--status-warn-fg) font-semibold"
			: "text-(--text-secondary)";
	const dotColor = isBreached ? "var(--status-danger-fg)" : isWarn ? "var(--status-warn-fg)" : "var(--text-secondary)";

	return (
		<span
			data-slot="stop-distance-bullet"
			data-status={isBreached ? "breached" : isWarn ? "warn" : "safe"}
			className={cn("inline-flex items-center justify-end gap-1.5 whitespace-nowrap", className)}
		>
			<svg width={widthPx} height={12} viewBox={`0 0 ${widthPx} 12`} aria-hidden="true" className="shrink-0">
				<rect x={2} y={5} width={widthPx - 4} height={2} rx={1} fill="var(--border-subtle)" />
				<line x1={warnX} y1={2} x2={warnX} y2={10} stroke="var(--status-warn-fg)" strokeWidth="1" opacity="0.65" />
				<circle cx={curX} cy={6} r={2.5} fill={dotColor} />
			</svg>
			<span className={cn("font-tabular text-xs", toneText)}>
				{distancePct >= 0 ? `+${distancePct.toFixed(1)}%` : `${distancePct.toFixed(1)}%`}
			</span>
		</span>
	);
}
