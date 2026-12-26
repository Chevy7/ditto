export interface ShareConservationScaleProps {
	readonly plannedShares: number;
	readonly bookedShares: number;
	readonly stoppedShares?: number;
	readonly confirmedPendingShares: number;
	readonly draftShares?: number | undefined;
	readonly lotUnit?: number | undefined;
	readonly ariaLabel?: string | undefined;
	readonly compact?: boolean | undefined;
	readonly locked?: boolean;
}

type SegmentKind = "booked" | "confirmed_pending" | "draft" | "remaining" | "stopped";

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
	stoppedShares = 0,
	confirmedPendingShares,
	draftShares = 0,
	lotUnit = 100,
	ariaLabel,
	compact = false,
	locked = false,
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
	const safeStopped = Math.min(safePlanned - safeBooked - safeConfirmed, Math.max(0, Math.round(stoppedShares)));
	const unconfirmed = safePlanned - safeBooked - safeConfirmed - safeStopped;
	const safeDraft = Math.min(unconfirmed, Math.max(0, Math.round(draftShares)));
	const safeRemaining = Math.max(0, unconfirmed - safeDraft);

	const unit = lotUnit > 0 ? lotUnit : 100;
	const amounts: readonly [SegmentKind, number][] = [
		["booked", safeBooked],
		["confirmed_pending", safeConfirmed],
		["draft", safeDraft],
		["remaining", safeRemaining],
		["stopped", safeStopped],
	];
	const discrete = safePlanned / unit <= 24 && amounts.every(([, amount]) => amount % unit === 0);
	const segments: ConservationSegment[] = [];
	let offset = 0;
	for (const [kind, amount] of amounts) {
		if (!amount) continue;
		const count = discrete ? amount / unit : 1;
		for (let i = 0; i < count; i++) {
			const shares = amount / count;
			segments.push({ index: offset, kind, shares });
			offset += shares;
		}
	}
	const gap = discrete ? 3 : 0;
	const svgW = 240;
	const svgH = compact ? 12 : 16;

	const computedAria =
		ariaLabel ??
		`计划 ${safePlanned} 股：已登记 ${safeBooked} 股，待登记 ${safeConfirmed} 股${safeDraft > 0 ? `，拟填 ${safeDraft} 股` : ""}${safeStopped > 0 ? `，已停 ${safeStopped} 股` : ""}，余 ${safeRemaining} 股`;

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
					const x = Number(((seg.index * (svgW + gap)) / safePlanned).toFixed(2));
					const w = Number(((seg.shares * (svgW + gap)) / safePlanned - gap).toFixed(2));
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
					if (seg.kind === "stopped")
						return (
							<rect
								key={seg.index}
								data-segment-kind="stopped"
								x={x + 0.5}
								y={svgH / 2 - 1.5}
								height={3}
								width={Math.max(1, w - 1)}
								fill="var(--text-tertiary)"
							/>
						);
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
				<div className="flex flex-wrap items-baseline gap-x-4 gap-y-0.5 font-data text-sm tabular-nums text-(--text-secondary)">
					<span>计划 {safePlanned} 股</span>
					<span>● 已登记 {safeBooked} 股</span>
					<span className="font-semibold text-(--brand-accent)">◇ 待登记 {safeConfirmed} 股</span>
					{safeStopped > 0 && <span>− 已停 {safeStopped} 股</span>}
					{safeDraft > 0 && <span>○ 拟填 {safeDraft} 股</span>}
					<span>
						{locked ? "已锁定" : safeRemaining > 0 ? "仍可安排" : "未确认余量"} {safeRemaining} 股
					</span>
				</div>
			)}
		</div>
	);
}
