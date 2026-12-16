export interface ShareConservationScaleProps {
	readonly plannedShares: number;
	readonly bookedShares: number;
	readonly confirmedPendingShares: number;
	readonly draftShares?: number | undefined;
	readonly lotUnit?: number | undefined;
	readonly ariaLabel?: string | undefined;
	readonly compact?: boolean | undefined;
}

type SegmentKind = "booked" | "confirmed_pending" | "draft" | "remaining";

interface ConservationSegment {
	readonly index: number;
	readonly kind: SegmentKind;
	readonly shares: number;
}

/**
 * V15 Share Conservation Scale:
 * Visualizes `planned = booked + confirmed_pending + draft + remaining`
 * in 100-share (or lotUnit) conserved blocks using pure SVG and OKLCH tokens.
 */
export function ShareConservationScale({
	plannedShares,
	bookedShares,
	confirmedPendingShares,
	draftShares = 0,
	lotUnit = 100,
	ariaLabel,
	compact = false,
}: ShareConservationScaleProps) {
	const safePlanned = Math.max(0, Math.round(plannedShares));
	if (safePlanned <= 0) {
		return (
			<span
				data-slot="share-conservation-scale"
				data-testid="share-conservation-empty"
				className="text-xs text-(--text-tertiary)"
			>
				无计划股数
			</span>
		);
	}

	const safeBooked = Math.min(safePlanned, Math.max(0, Math.round(bookedShares)));
	const safeConfirmed = Math.min(safePlanned - safeBooked, Math.max(0, Math.round(confirmedPendingShares)));
	const unconfirmed = Math.max(0, safePlanned - safeBooked - safeConfirmed);
	const safeDraft = Math.min(unconfirmed, Math.max(0, Math.round(draftShares)));
	const safeRemaining = Math.max(0, unconfirmed - safeDraft);

	const unit = lotUnit > 0 ? lotUnit : 100;
	const rawBlocks = Math.ceil(safePlanned / unit);
	// Cap rendered discrete segments at 24 so huge share counts stay crisp while exact proportions remain conserved.
	const effectiveUnit = rawBlocks > 24 ? Math.ceil(safePlanned / 24) : unit;

	const bookedBlocks = Math.round(safeBooked / effectiveUnit);
	const confirmedBlocks = Math.round(safeConfirmed / effectiveUnit);
	const draftBlocks = Math.round(safeDraft / effectiveUnit);
	const totalBlocks = Math.max(1, Math.round(safePlanned / effectiveUnit));

	const segments: ConservationSegment[] = [];
	for (let i = 0; i < totalBlocks; i += 1) {
		let kind: SegmentKind = "remaining";
		if (i < bookedBlocks) {
			kind = "booked";
		} else if (i < bookedBlocks + confirmedBlocks) {
			kind = "confirmed_pending";
		} else if (i < bookedBlocks + confirmedBlocks + draftBlocks) {
			kind = "draft";
		}
		segments.push({ index: i, kind, shares: effectiveUnit });
	}

	const gap = 3;
	const svgW = 240;
	const svgH = compact ? 12 : 16;
	const segW = Math.max(4, (svgW - gap * (segments.length - 1)) / segments.length);

	const computedAria =
		ariaLabel ??
		`计划 ${safePlanned} 股：已登记 ${safeBooked} 股，待登记 ${safeConfirmed} 股${safeDraft > 0 ? `，拟填 ${safeDraft} 股` : ""}，余 ${safeRemaining} 股`;

	return (
		<div data-slot="share-conservation-scale" className="space-y-1">
			<svg
				role="img"
				aria-label={computedAria}
				viewBox={`0 0 ${svgW} ${svgH}`}
				className={`w-full max-w-[15rem] ${compact ? "h-3" : "h-4"}`}
				preserveAspectRatio="none"
			>
				{segments.map((seg) => {
					const x = Number((seg.index * (segW + gap)).toFixed(2));
					const w = Number(segW.toFixed(2));
					if (seg.kind === "booked") {
						return (
							<rect
								key={seg.index}
								data-segment-kind="booked"
								x={x}
								y={1}
								width={w}
								height={svgH - 2}
								rx={2}
								fill="var(--text-primary)"
							/>
						);
					}
					if (seg.kind === "confirmed_pending") {
						return (
							<rect
								key={seg.index}
								data-segment-kind="confirmed_pending"
								x={x}
								y={1}
								width={w}
								height={svgH - 2}
								rx={2}
								fill="var(--brand-accent)"
							/>
						);
					}
					if (seg.kind === "draft") {
						return (
							<rect
								key={seg.index}
								data-segment-kind="draft"
								x={x + 0.75}
								y={1.75}
								width={Math.max(2, w - 1.5)}
								height={svgH - 3.5}
								rx={2}
								fill="none"
								stroke="var(--brand-accent)"
								strokeWidth={1.5}
								strokeDasharray="2.5 1.5"
							/>
						);
					}
					return (
						<rect
							key={seg.index}
							data-segment-kind="remaining"
							x={x + 0.5}
							y={1.5}
							width={Math.max(2, w - 1)}
							height={svgH - 3}
							rx={2}
							fill="var(--surface-muted)"
							stroke="var(--border-strong)"
							strokeWidth={1}
						/>
					);
				})}
			</svg>
			{!compact && (
				<div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 font-data text-xs tabular-nums text-(--text-secondary)">
					<span>
						● 已登记 {safeBooked} / {safePlanned} 股
					</span>
					{safeConfirmed > 0 && <span className="text-(--brand-accent)">◇ 待登记 {safeConfirmed} 股</span>}
					{safeDraft > 0 && <span className="text-(--brand-accent)">○ 拟填 {safeDraft} 股</span>}
					<span>余 {safeRemaining} 股</span>
				</div>
			)}
		</div>
	);
}
