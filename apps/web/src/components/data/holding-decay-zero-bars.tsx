import { useEffect, useId, useRef, useState } from "react";

export interface HoldingDecayBarItem {
	readonly key: string;
	readonly label: string;
	readonly value: number;
	readonly formattedValue: string;
	readonly subtitle?: string | undefined;
	readonly emphasis?: "default" | "accent" | "warn" | undefined;
}

export interface HoldingDecayDifferenceBracket {
	readonly fromKey: string;
	readonly toKey: string;
	readonly label: string;
}

export interface HoldingDecayZeroBarsProps {
	readonly title: string;
	readonly subtitle?: string | undefined;
	readonly items: readonly HoldingDecayBarItem[];
	readonly activeKey?: string | null | undefined;
	readonly onSelect?: ((key: string) => void) | undefined;
	readonly differenceBracket?: HoldingDecayDifferenceBracket | null | undefined;
	readonly testId?: string | undefined;
}

const DEFAULT_CHART_WIDTH = 420;
const PLOT_HEIGHT = 48;
const PAD_LEFT = 24;
const PAD_RIGHT = 24;
const PAD_BOTTOM = 38;

function resolveFillToken(item: HoldingDecayBarItem): string {
	if (item.emphasis === "warn") return "var(--status-warn-fg)";
	if (item.emphasis === "accent") return "var(--brand-accent)";
	return item.value >= 0 ? "var(--chart-quantile-4)" : "var(--chart-series-neutral)";
}

/**
 * Shared zero-baseline proportional decay bar chart (V15 visual primitive):
 * - All bars anchor strictly to the same horizontal zero baseline (`zeroY`)
 * - Bar heights scale strictly proportionally to signed values
 * - Value labels sit strictly outside bar rects (above positive bars, below negative bars)
 * - 1:1 ResizeObserver viewBox guarantees every SVG <text fontSize={12}> renders >= 12 CSS px
 * - Dual-negative difference bracket anchors safely above zero line without overlapping bars/labels
 */
export function HoldingDecayZeroBars({
	title,
	subtitle,
	items,
	activeKey = null,
	onSelect,
	differenceBracket = null,
	testId = "holding-decay-zero-bars",
}: HoldingDecayZeroBarsProps) {
	const headingId = useId();
	const containerRef = useRef<HTMLElement | null>(null);
	const [chartWidth, setChartWidth] = useState(DEFAULT_CHART_WIDTH);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			// Subtract horizontal padding (~20px) so the SVG coordinate space matches rendered CSS px 1:1.
			if (w > 120) setChartWidth(Math.max(240, Math.round(w - 20)));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const hasBracket = differenceBracket !== null;
	const padTop = hasBracket ? 38 : 22;
	const chartHeight = padTop + PLOT_HEIGHT + PAD_BOTTOM;

	const maxPos = Math.max(0, ...items.map((item) => (item.value > 0 ? item.value : 0)));
	const maxNeg = Math.max(0, ...items.map((item) => (item.value < 0 ? Math.abs(item.value) : 0)));
	const span = Math.max(0.001, maxPos + maxNeg);
	const zeroY = padTop + (maxPos / span) * PLOT_HEIGHT;

	const slotWidth = (chartWidth - PAD_LEFT - PAD_RIGHT) / Math.max(items.length, 1);
	const barWidth = Math.min(48, Math.max(18, slotWidth * 0.56));

	const geomByKey = new Map<
		string,
		{
			readonly value: number;
			readonly centerX: number;
			readonly barX: number;
			readonly barY: number;
			readonly barHeight: number;
			readonly labelY: number;
		}
	>();

	const geometries = items.map((item, idx) => {
		const slotX = PAD_LEFT + idx * slotWidth;
		const centerX = slotX + slotWidth / 2;
		const rawHeight = (Math.abs(item.value) / span) * PLOT_HEIGHT;
		const barHeight = Math.max(2, rawHeight);
		const isPositive = item.value >= 0;
		const barY = isPositive ? zeroY - barHeight : zeroY;
		// Place value labels strictly outside the bar height region so they never obscure height or collide with x-axis labels
		const labelY = isPositive ? barY - 6 : barY + barHeight + 13;
		const geom = {
			value: item.value,
			centerX,
			barX: centerX - barWidth / 2,
			barY,
			barHeight,
			labelY,
		};
		geomByKey.set(item.key, geom);
		return { item, slotX, ...geom };
	});

	const bracketFrom = differenceBracket ? geomByKey.get(differenceBracket.fromKey) : undefined;
	const bracketTo = differenceBracket ? geomByKey.get(differenceBracket.toKey) : undefined;
	const bothNegative =
		bracketFrom !== undefined && bracketTo !== undefined && bracketFrom.value < 0 && bracketTo.value < 0;
	// For dual-negative bars (e.g. Q4/Q5 both below 0), place bracket strictly above the zero baseline
	// so it never collides with downward bars or value labels sitting beneath the bars.
	const bracketY =
		bracketFrom && bracketTo
			? bothNegative
				? Math.max(22, zeroY - 12)
				: Math.max(22, Math.min(bracketFrom.barY, bracketTo.barY) - 22)
			: 22;
	const bracketLabelY = Math.max(13, bracketY - 6);
	const bracketLabelX =
		bracketFrom && bracketTo
			? Math.max(76, Math.min(chartWidth - 76, (bracketFrom.centerX + bracketTo.centerX) / 2))
			: chartWidth / 2;

	return (
		<section
			ref={containerRef}
			aria-labelledby={headingId}
			data-testid={testId}
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5"
		>
			<header className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
				<h4 id={headingId} className="text-xs font-semibold text-(--text-primary)">
					{title}
				</h4>
				{subtitle && <span className="font-data text-xs text-(--text-tertiary)">{subtitle}</span>}
			</header>

			{items.length === 0 ? (
				<p className="py-4 text-center text-xs text-(--text-tertiary)">暂无可绘制的衰减样本。</p>
			) : (
				<svg
					viewBox={`0 0 ${chartWidth} ${chartHeight}`}
					width="100%"
					height={chartHeight}
					role={onSelect ? "group" : "img"}
					aria-label={`${title}（共用零基线比例柱图）`}
					className="block w-full"
				>
					<title>{title}</title>

					{/* Shared zero baseline */}
					<line
						data-testid="holding-decay-zero-line"
						x1={PAD_LEFT}
						x2={chartWidth - PAD_RIGHT}
						y1={zeroY}
						y2={zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth={1.25}
					/>

					{/* Optional Q4/Q5 difference bracket */}
					{differenceBracket && bracketFrom && bracketTo && (
						<g data-testid="holding-decay-bracket" data-placement={bothNegative ? "above-zero" : "above-bars"}>
							<path
								d={`M ${bracketFrom.centerX} ${bracketY + 6} L ${bracketFrom.centerX} ${bracketY} L ${bracketTo.centerX} ${bracketY} L ${bracketTo.centerX} ${bracketY + 6}`}
								fill="none"
								stroke="var(--status-warn-fg)"
								strokeWidth={1.25}
							/>
							<text
								x={bracketLabelX}
								y={bracketLabelY}
								textAnchor="middle"
								fill="var(--status-warn-fg)"
								fontSize={12}
								fontWeight={600}
								className="font-data tabular-nums"
							>
								{differenceBracket.label}
							</text>
						</g>
					)}

					{geometries.map(({ item, slotX, centerX, barX, barY, barHeight, labelY }) => {
						const isActive = activeKey === item.key;
						return (
							<g key={item.key}>
								<rect
									data-testid={`holding-decay-bar-${item.key}`}
									x={barX}
									y={barY}
									width={barWidth}
									height={barHeight}
									rx={2}
									fill={resolveFillToken(item)}
									stroke={isActive ? "var(--border-focus)" : "none"}
									strokeWidth={isActive ? 2 : 0}
								/>
								<text
									data-testid={`holding-decay-label-${item.key}`}
									x={centerX}
									y={labelY}
									textAnchor="middle"
									fill="var(--text-primary)"
									fontSize={12}
									fontWeight={isActive ? 700 : 500}
									className="font-data tabular-nums"
								>
									{item.formattedValue}
								</text>
								<text
									x={centerX}
									y={chartHeight - 6}
									textAnchor="middle"
									fill={isActive ? "var(--text-primary)" : "var(--text-secondary)"}
									fontSize={12}
									fontWeight={isActive ? 600 : 400}
									className="font-data"
								>
									{item.label}
								</text>
								{onSelect && (
									<foreignObject x={slotX} y={0} width={slotWidth} height={chartHeight}>
										<button
											type="button"
											data-testid={`holding-decay-hit-${item.key}`}
											aria-label={`选择 ${item.label}（${item.formattedValue}）`}
											aria-pressed={isActive}
											onClick={() => onSelect(item.key)}
											className="block h-full w-full cursor-pointer border-0 bg-transparent p-0 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										/>
									</foreignObject>
								)}
							</g>
						);
					})}
				</svg>
			)}
		</section>
	);
}
