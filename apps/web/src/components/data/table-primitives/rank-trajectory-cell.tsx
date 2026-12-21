import { createLinearScale } from "@/components/data/vis-primitives";
import { cn } from "@/lib/utils";

export interface RankTrajectoryCellProps {
	readonly previousRank: number | null | undefined;
	readonly currentRank: number;
	readonly buyLineK1?: number;
	readonly exitLineK2?: number;
	readonly maxRank?: number;
	readonly widthPx?: number;
	readonly heightPx?: number;
	readonly className?: string;
}

/**
 * V15 Table Micro-Primitive 2: Rank trajectory cell (`○前 → ●今 │ 越右越前`).
 * - Right-hand `Top K1` entry zone is shaded with subtle 4% steel-blue fill
 * - Fixed vertical ticks mark `exitLineK2` (left) and `buyLineK1` (right) identically across rows
 * - Crossings render a tapering directional wedge from hollow `○` previous rank to solid `●` current rank
 */
export function RankTrajectoryCell({
	previousRank,
	currentRank,
	buyLineK1 = 10,
	exitLineK2 = 30,
	maxRank = 40,
	widthPx = 112,
	heightPx = 18,
	className,
}: RankTrajectoryCellProps) {
	const padX = 6;
	const scale = createLinearScale({
		domain: [maxRank, 1],
		range: [padX, widthPx - padX],
		clamp: true,
	});
	const midY = heightPx / 2;
	const k1X = scale(buyLineK1);
	const k2X = scale(exitLineK2);
	const currX = scale(currentRank);
	const prevX =
		previousRank !== null && previousRank !== undefined && Number.isFinite(previousRank) ? scale(previousRank) : null;

	const entered =
		previousRank !== null && previousRank !== undefined && previousRank > buyLineK1 && currentRank <= buyLineK1;
	const exited =
		previousRank !== null && previousRank !== undefined && previousRank <= exitLineK2 && currentRank > exitLineK2;
	const improved = prevX !== null && currX > prevX + 2;
	const declined = prevX !== null && currX < prevX - 2;

	const strokeColor = entered ? "var(--brand-accent)" : exited ? "var(--status-warn-fg)" : "var(--text-secondary)";

	// Tapering directional wedge polygon pointing from prevX toward currX
	const wedgePoints =
		prevX !== null && Math.abs(currX - prevX) >= 4
			? `${prevX},${midY - 0.7} ${currX},${midY - 2.3} ${currX},${midY + 2.3} ${prevX},${midY + 0.7}`
			: null;

	const ariaLabel =
		previousRank !== null && previousRank !== undefined
			? `排名由第 ${previousRank} 名变为第 ${currentRank} 名（买入线前 ${buyLineK1}，退出线第 ${exitLineK2}）`
			: `当前排名第 ${currentRank} 名（买入线前 ${buyLineK1}，退出线第 ${exitLineK2}）`;

	return (
		<span
			data-slot="rank-trajectory-cell"
			data-crossing={entered ? "enter" : exited ? "exit" : improved ? "up" : declined ? "down" : "steady"}
			className={cn("inline-flex items-center", className)}
		>
			<svg width={widthPx} height={heightPx} viewBox={`0 0 ${widthPx} ${heightPx}`} role="img" aria-label={ariaLabel}>
				{/* Top K1 4% steel-blue entry zone on right side */}
				<rect
					x={k1X}
					y={2}
					width={Math.max(2, widthPx - padX - k1X)}
					height={heightPx - 4}
					fill="var(--brand-accent)"
					fillOpacity="0.06"
				/>
				{/* Track */}
				<line x1={padX} y1={midY} x2={widthPx - padX} y2={midY} stroke="var(--border-default)" strokeWidth="1" />
				{/* Exit line K2 & Buy line K1 fixed ticks */}
				<line
					x1={k2X}
					y1={3}
					x2={k2X}
					y2={heightPx - 3}
					stroke="var(--border-strong)"
					strokeWidth="1"
					strokeDasharray="2 1"
				/>
				<line
					x1={k1X}
					y1={3}
					x2={k1X}
					y2={heightPx - 3}
					stroke="var(--brand-accent)"
					strokeWidth="1"
					strokeDasharray="2 1"
				/>

				{/* Directional tapering wedge */}
				{wedgePoints && <polygon points={wedgePoints} fill={strokeColor} fillOpacity="0.45" />}

				{/* Previous hollow circle ○ */}
				{prevX !== null && (
					<circle
						cx={prevX}
						cy={midY}
						r="2.75"
						fill="var(--surface-panel-base)"
						stroke={strokeColor}
						strokeWidth="1.4"
					/>
				)}

				{/* Current solid endpoint ● (vertical tick + solid dot) */}
				<line x1={currX} y1={midY - 4.5} x2={currX} y2={midY + 4.5} stroke={strokeColor} strokeWidth="1.5" />
				<circle cx={currX} cy={midY} r="2.25" fill={strokeColor} />
			</svg>
		</span>
	);
}
