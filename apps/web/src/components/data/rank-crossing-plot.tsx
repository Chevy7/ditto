export interface RankCrossingPlotProps {
	readonly rank: number | null;
	readonly prevRank: number | null;
	readonly previousOutside?: boolean | undefined;
	readonly k1?: number | undefined;
	readonly k2?: number | undefined;
	readonly maxRank?: number | undefined;
	readonly instrumentName?: string | undefined;
	readonly stayDays?: number | null | undefined;
}

export interface RankCrossingLegendProps {
	readonly k1?: number | undefined;
	readonly k2?: number | undefined;
}

const SVG_W = 180;
const SVG_H = 24;
const PAD_X = 12;
const TRACK_W = SVG_W - PAD_X * 2;
const MID_Y = 12;

/**
 * Maps rank 1..maxRank onto fixed horizontal SVG coordinates so better rank (#1)
 * is strictly further right ("右移升名"), and K1 / K2 stay locked across all filters.
 */
function rankToX(rank: number, maxRank: number): number {
	const safeMax = Math.max(2, maxRank);
	const clamped = Math.min(safeMax, Math.max(1, rank));
	return Number((PAD_X + ((safeMax - clamped) / (safeMax - 1)) * TRACK_W).toFixed(2));
}

export function RankCrossingLegend({ k1 = 10, k2 = 30 }: RankCrossingLegendProps) {
	return (
		<div
			data-testid="rank-crossing-legend"
			className="flex flex-wrap items-center gap-2 text-sm font-normal text-(--text-secondary)"
		>
			<span>○ 前次 → ● 本次 · 右移升名</span>
			<span className="font-data text-(--text-tertiary)">
				K₁ #{k1} / K₂ #{k2}
			</span>
		</div>
	);
}

/**
 * V15 Rank Crossing Plot (PF-4 Fix):
 * - Fixed K1=10 and K2=30 x-coordinates locked across every filter state
 * - Explicit directional micro-arrow on threshold-crossing segments (entry right / exit left)
 * - Quiet muted single dot for non-crossing incumbent rows
 * - Locked 24px row height and complete ARIA description
 */
export function RankCrossingPlot({
	rank,
	prevRank,
	previousOutside = false,
	k1 = 10,
	k2 = 30,
	maxRank = 50,
	instrumentName = "标的",
	stayDays,
}: RankCrossingPlotProps) {
	// Lock effectiveMax strictly to the shared maxRank & k2 so K1/K2 vertical
	// guide hairlines remain pixel-aligned across EVERY row (PF-4 invariant).
	const effectiveMax = Math.max(maxRank, k2 + 10);
	const k1X = rankToX(k1, effectiveMax);
	const k2X = rankToX(k2, effectiveMax);

	const todayRank = rank ?? effectiveMax;
	const yestRank = prevRank;
	const todayX = rankToX(todayRank, effectiveMax);
	const prevX = yestRank !== null ? rankToX(yestRank, effectiveMax) : null;

	const crossedEntry = rank !== null && rank <= k1 && (yestRank === null ? previousOutside : yestRank > k1);
	const crossedExit = (rank === null || rank > k2) && yestRank !== null && yestRank <= k2;
	const crossingKind: "entry" | "exit" | "none" = crossedEntry ? "entry" : crossedExit ? "exit" : "none";
	const direction: "right" | "left" | "none" =
		crossingKind === "entry" ? "right" : crossingKind === "exit" ? "left" : "none";

	const strokeColor =
		crossingKind === "entry"
			? "var(--market-up-fg)"
			: crossingKind === "exit"
				? "var(--market-down-fg)"
				: "var(--text-tertiary)";

	const crossingText =
		crossingKind === "entry"
			? `右移升名穿越买入线 K₁ #${k1}`
			: crossingKind === "exit"
				? `左移跌出退出线 K₂ #${k2}`
				: yestRank === null && !previousOutside
					? "无法判断穿线"
					: "未穿线";
	const ariaLabel = `${instrumentName}：${yestRank !== null ? `前次 #${yestRank}` : previousOutside ? "前次榜外" : "前次名次未知"} → 本次 ${rank !== null ? `#${rank}` : "榜外"}，${crossingText}${stayDays ? `，在榜 ${stayDays} 日` : ""}`;

	// Compute directional micro-arrow near target point for crossing segments
	const arrowTipX = direction === "right" ? todayX - 4 : todayX + 4;
	const arrowPoints =
		direction === "right"
			? `${arrowTipX},${MID_Y} ${arrowTipX - 5},${MID_Y - 3} ${arrowTipX - 5},${MID_Y + 3}`
			: direction === "left"
				? `${arrowTipX},${MID_Y} ${arrowTipX + 5},${MID_Y - 3} ${arrowTipX + 5},${MID_Y + 3}`
				: "";

	return (
		<div className="flex flex-col items-start gap-0.5">
			<span className="font-tabular text-sm font-medium text-(--text-primary)">
				{prevRank ?? (previousOutside ? "榜外" : "前次未知")} → {rank ?? "榜外"}
				{crossedEntry ? ` · 进入前 ${k1}` : crossedExit ? ` · 跌出前 ${k2}` : ""}
			</span>
			<svg
				role="img"
				aria-label={ariaLabel}
				data-slot="rank-crossing-plot"
				data-testid="rank-crossing-plot"
				data-k1-x={k1X}
				data-k2-x={k2X}
				data-crossing={crossingKind}
				data-crossing-direction={direction}
				viewBox={`0 0 ${SVG_W} ${SVG_H}`}
				className="h-6 w-[180px] shrink-0"
			>
				{/* Quiet horizontal baseline */}
				<line x1={PAD_X} y1={MID_Y} x2={SVG_W - PAD_X} y2={MID_Y} stroke="var(--border-subtle)" strokeWidth={1} />
				{/* Locked K2 (exit threshold) vertical dashed hairline */}
				<line
					x1={k2X}
					y1={2}
					x2={k2X}
					y2={SVG_H - 2}
					stroke="var(--border-strong)"
					strokeWidth={1}
					strokeDasharray="2 2"
				/>
				{/* Locked K1 (entry threshold) vertical dashed hairline */}
				<line
					x1={k1X}
					y1={2}
					x2={k1X}
					y2={SVG_H - 2}
					stroke="var(--brand-accent)"
					strokeWidth={1}
					strokeDasharray="2 2"
				/>

				{crossingKind !== "none" ? (
					<>
						{/* Crossing segment from yesterday hollow circle to today solid dot */}
						{prevX !== null && (
							<line x1={prevX} y1={MID_Y} x2={todayX} y2={MID_Y} stroke={strokeColor} strokeWidth={1.75} />
						)}
						{arrowPoints && <polygon data-crossing-arrow={direction} points={arrowPoints} fill={strokeColor} />}
						{prevX !== null && (
							<circle
								cx={prevX}
								cy={MID_Y}
								r={3.25}
								fill="var(--surface-panel-base)"
								stroke={strokeColor}
								strokeWidth={1.5}
							/>
						)}
						<circle cx={todayX} cy={MID_Y} r={3.75} fill={strokeColor} />
					</>
				) : (
					/* Quiet incumbent row: subtle dot with faint trail, zero heavy arrow */
					<>
						{prevX !== null && prevX !== todayX && (
							<line x1={prevX} y1={MID_Y} x2={todayX} y2={MID_Y} stroke="var(--border-default)" strokeWidth={1} />
						)}
						<circle cx={todayX} cy={MID_Y} r={2.75} fill="var(--text-tertiary)" />
					</>
				)}
			</svg>
		</div>
	);
}
