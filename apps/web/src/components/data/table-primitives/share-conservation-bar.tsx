import { cn } from "@/lib/utils";

export interface ShareConservationBarProps {
	readonly plannedShares: number;
	readonly bookedShares: number;
	readonly confirmedPendingShares?: number;
	readonly draftShares?: number;
	readonly widthPx?: number;
	readonly className?: string;
}

/**
 * V15 Table Micro-Primitive 4: Compact inline share conservation bar for signal queue rows.
 * Visualizes `booked + confirmedPending + draft + remaining === plannedShares`.
 */
export function ShareConservationBar({
	plannedShares,
	bookedShares,
	confirmedPendingShares = 0,
	draftShares = 0,
	widthPx = 64,
	className,
}: ShareConservationBarProps) {
	const total = Math.max(0, plannedShares);
	if (total <= 0) return null;

	const booked = Math.min(total, Math.max(0, bookedShares));
	const confirmed = Math.min(total - booked, Math.max(0, confirmedPendingShares));
	const draft = Math.min(total - booked - confirmed, Math.max(0, draftShares));
	const wBooked = (booked / total) * widthPx;
	const wConfirmed = (confirmed / total) * widthPx;
	const wDraft = (draft / total) * widthPx;

	return (
		<svg
			width={widthPx}
			height={6}
			viewBox={`0 0 ${widthPx} 6`}
			role="img"
			aria-label={`计划 ${total} 股：已录 ${booked}、待登 ${confirmed}、试算 ${draft}`}
			data-slot="share-conservation-bar"
			className={cn("inline-block shrink-0 align-middle", className)}
		>
			<rect
				x={0}
				y={1}
				width={widthPx}
				height={4}
				rx={1}
				fill="var(--surface-canvas)"
				stroke="var(--border-subtle)"
				strokeWidth="0.75"
			/>
			{wBooked > 0 && <rect x={0} y={1} width={wBooked} height={4} rx={1} fill="var(--text-primary)" />}
			{wConfirmed > 0 && <rect x={wBooked} y={1} width={wConfirmed} height={4} fill="var(--brand-accent)" />}
			{wDraft > 0 && <rect x={wBooked + wConfirmed} y={1} width={wDraft} height={4} fill="var(--status-warn-fg)" />}
		</svg>
	);
}
