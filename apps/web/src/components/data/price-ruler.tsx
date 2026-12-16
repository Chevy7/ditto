export interface PriceRulerProps {
	readonly stopPrice?: number | null | undefined;
	readonly entryPrice?: number | null | undefined;
	readonly spotPrice?: number | null | undefined;
	readonly targetPrice?: number | null | undefined;
	readonly currencySymbol?: string | undefined;
	readonly ariaLabel?: string | undefined;
}

const SVG_W = 196;
const SVG_H = 26;
const PAD_X = 12;
const TRACK_W = SVG_W - PAD_X * 2;
const LINE_Y = 13;

function isFinitePositive(value: number | null | undefined): value is number {
	return typeof value === "number" && Number.isFinite(value) && value > 0;
}

/**
 * V15 Proportional Price Ruler:
 * Renders stop / entry / spot / target on a proportional pure SVG axis using
 * OKLCH tokens (zero inline styles).
 */
export function PriceRuler({
	stopPrice,
	entryPrice,
	spotPrice,
	targetPrice,
	currencySymbol = "¥",
	ariaLabel,
}: PriceRulerProps) {
	const values: number[] = [];
	if (isFinitePositive(stopPrice)) values.push(stopPrice);
	if (isFinitePositive(entryPrice)) values.push(entryPrice);
	if (isFinitePositive(spotPrice)) values.push(spotPrice);
	if (isFinitePositive(targetPrice)) values.push(targetPrice);

	if (values.length === 0) {
		return (
			<span data-slot="price-ruler" data-testid="price-ruler-empty" className="text-xs text-(--text-tertiary)">
				未设价位标尺
			</span>
		);
	}

	const rawMin = Math.min(...values);
	const rawMax = Math.max(...values);
	const rawSpan = rawMax - rawMin;
	const pad = rawSpan > 0 ? rawSpan * 0.1 : Math.max(rawMin * 0.05, 1);
	const minP = rawMin - pad;
	const maxP = rawMax + pad;
	const toX = (price: number): number =>
		Number((PAD_X + ((price - minP) / Math.max(0.0001, maxP - minP)) * TRACK_W).toFixed(2));

	const xStop = isFinitePositive(stopPrice) ? toX(stopPrice) : null;
	const xEntry = isFinitePositive(entryPrice) ? toX(entryPrice) : null;
	const xSpot = isFinitePositive(spotPrice) ? toX(spotPrice) : null;
	const xTarget = isFinitePositive(targetPrice) ? toX(targetPrice) : null;

	const rr =
		isFinitePositive(stopPrice) &&
		isFinitePositive(entryPrice) &&
		isFinitePositive(targetPrice) &&
		entryPrice > stopPrice &&
		targetPrice > entryPrice
			? (targetPrice - entryPrice) / (entryPrice - stopPrice)
			: null;

	const parts: string[] = [];
	if (isFinitePositive(stopPrice)) parts.push(`止损 ${stopPrice.toFixed(2)}`);
	if (isFinitePositive(entryPrice)) parts.push(`入场 ${entryPrice.toFixed(2)}`);
	if (isFinitePositive(spotPrice)) parts.push(`现价 ${spotPrice.toFixed(2)}`);
	if (isFinitePositive(targetPrice)) parts.push(`目标 ${targetPrice.toFixed(2)}`);
	if (rr !== null) parts.push(`盈亏比 ${rr.toFixed(1)}R`);

	const computedAria = ariaLabel ?? `价位标尺（${currencySymbol}）：${parts.join(" · ")}`;

	return (
		<div data-slot="price-ruler" className="flex flex-col gap-0.5">
			<svg role="img" aria-label={computedAria} viewBox={`0 0 ${SVG_W} ${SVG_H}`} className="h-6.5 w-[196px] shrink-0">
				{/* Track */}
				<line
					x1={PAD_X}
					y1={LINE_Y}
					x2={SVG_W - PAD_X}
					y2={LINE_Y}
					stroke="var(--border-default)"
					strokeWidth={2}
					strokeLinecap="round"
				/>
				{/* Risk band between stop and entry */}
				{xStop !== null && xEntry !== null && (
					<line
						x1={Math.min(xStop, xEntry)}
						y1={LINE_Y}
						x2={Math.max(xStop, xEntry)}
						y2={LINE_Y}
						stroke="var(--status-danger-fg)"
						strokeWidth={3}
					/>
				)}
				{/* Reward band between entry and target */}
				{xEntry !== null && xTarget !== null && (
					<line
						x1={Math.min(xEntry, xTarget)}
						y1={LINE_Y}
						x2={Math.max(xEntry, xTarget)}
						y2={LINE_Y}
						stroke="var(--status-ok-fg)"
						strokeWidth={3}
					/>
				)}
				{/* Stop mark */}
				{xStop !== null && (
					<line
						data-price-mark="stop"
						data-x={xStop}
						x1={xStop}
						y1={6}
						x2={xStop}
						y2={20}
						stroke="var(--status-danger-fg)"
						strokeWidth={2}
					/>
				)}
				{/* Entry mark */}
				{xEntry !== null && (
					<line
						data-price-mark="entry"
						data-x={xEntry}
						x1={xEntry}
						y1={5}
						x2={xEntry}
						y2={21}
						stroke="var(--brand-accent)"
						strokeWidth={2}
					/>
				)}
				{/* Target mark */}
				{xTarget !== null && (
					<polygon
						data-price-mark="target"
						data-x={xTarget}
						points={`${xTarget},5 ${xTarget + 4},13 ${xTarget},21 ${xTarget - 4},13`}
						fill="var(--status-ok-fg)"
					/>
				)}
				{/* Spot mark */}
				{xSpot !== null && (
					<circle
						data-price-mark="spot"
						data-x={xSpot}
						cx={xSpot}
						cy={LINE_Y}
						r={4}
						fill="var(--text-primary)"
						stroke="var(--surface-panel-base)"
						strokeWidth={1.5}
					/>
				)}
			</svg>
			<div className="flex flex-wrap items-center gap-x-2 font-data text-xs tabular-nums text-(--text-tertiary)">
				{isFinitePositive(stopPrice) && <span className="text-(--status-danger-fg)">止 {stopPrice.toFixed(2)}</span>}
				{isFinitePositive(entryPrice) && <span className="text-(--brand-accent)">入 {entryPrice.toFixed(2)}</span>}
				{isFinitePositive(targetPrice) && <span className="text-(--status-ok-fg)">标 {targetPrice.toFixed(2)}</span>}
				{rr !== null && <span>{rr.toFixed(1)}R</span>}
			</div>
		</div>
	);
}
