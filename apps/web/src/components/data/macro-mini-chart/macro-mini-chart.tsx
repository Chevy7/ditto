import { type Ref, useEffect, useId, useMemo, useRef, useState } from "react";
import { resolveVerticalLabelPositions } from "@/components/data/vis-primitives";
import { cn } from "@/lib/utils";

export type MiniChartLineStyle = "solid" | "dashed" | "dotted";

export interface MacroMiniChartSeries {
	readonly id: string;
	readonly label: string;
	readonly values: readonly (number | null)[];
	readonly color: string;
	readonly lineStyle?: MiniChartLineStyle;
	readonly axis?: "left" | "right";
	readonly formatValue?: (value: number) => string;
	readonly formatEndValue?: (value: number) => string;
}

export interface MacroMiniChartBand {
	readonly low: number;
	readonly mid?: number | null;
	readonly high: number;
	readonly label?: string;
}

export interface MacroMiniChartProps {
	readonly title: string;
	readonly ariaLabel: string;
	readonly dates: readonly string[];
	/** The rendered date span, excluding both label gutters, for pointer hit testing. */
	readonly dateAxisRef?: Ref<SVGLineElement>;
	readonly series: readonly MacroMiniChartSeries[];
	readonly band?: MacroMiniChartBand | null;
	readonly zeroLine?: boolean;
	readonly height?: number;
	readonly emptyMessage?: string;
	readonly className?: string;
}

const VIEW_WIDTH = 520;
const MIN_VIEW_WIDTH = 280;
const PAD_LEFT = 52;
const PAD_RIGHT = 112;
const PAD_TOP = 16;
const PAD_BOTTOM = 26;
// A 12px end label needs 13px of vertical room before it touches its neighbour.
const END_LABEL_MIN_GAP = 13;

/**
 * Vertical positions for the right-end labels: each one as close to its own line end as
 * possible, but never nearer than ``minGap`` to the next and never outside [top, bottom].
 * When the labels cannot fit at all, they share the track evenly (gap below ``minGap``).
 */
export function spreadEndLabels(desired: readonly number[], minGap: number, top: number, bottom: number): number[] {
	return resolveVerticalLabelPositions(
		desired.map((desiredY) => ({ desiredY })),
		{ minY: top, maxY: bottom, minGap, overflowMode: "even" },
	);
}

function strokeDashArray(style: MiniChartLineStyle | undefined): string | undefined {
	if (style === "dashed") return "5 3";
	if (style === "dotted") return "2 3";
	return undefined;
}

function domainFor(
	values: readonly number[],
	includeZero: boolean,
	band?: MacroMiniChartBand | null,
): [number, number] {
	let min = Number.POSITIVE_INFINITY;
	let max = Number.NEGATIVE_INFINITY;
	for (const v of values) {
		if (v < min) min = v;
		if (v > max) max = v;
	}
	if (band) {
		min = Math.min(min, band.low);
		max = Math.max(max, band.high);
	}
	if (includeZero) {
		min = Math.min(min, 0);
		max = Math.max(max, 0);
	}
	if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1];
	if (min === max) {
		const pad = Math.abs(min) * 0.1 || 1;
		return [min - pad, max + pad];
	}
	const margin = (max - min) * 0.08;
	return [min - margin, max + margin];
}

function buildPath(
	values: readonly (number | null)[],
	count: number,
	plotSize: { readonly width: number; readonly height: number },
	[min, max]: [number, number],
): {
	readonly path: string;
	readonly isolated: string;
	readonly lastX: number;
	readonly lastY: number;
	readonly lastValue: number;
	readonly finiteCount: number;
	readonly lastIndex: number;
} | null {
	const { width: plotW, height: plotH } = plotSize;
	const span = max - min || 1;
	const parts: string[] = [];
	const isolated: string[] = [];
	let drawing = false;
	let lastX = PAD_LEFT;
	let lastY = PAD_TOP + plotH / 2;
	let lastValue = Number.NaN;
	let finiteCount = 0;
	let lastIndex = -1;

	for (let i = 0; i < count; i++) {
		const val = values[i];
		if (val === null || val === undefined || !Number.isFinite(val)) {
			drawing = false;
			continue;
		}
		const x = PAD_LEFT + (count <= 1 ? plotW / 2 : (i / (count - 1)) * plotW);
		const y = PAD_TOP + ((max - val) / span) * plotH;
		const point = `${x.toFixed(1)},${y.toFixed(1)}`;
		if (!drawing && (i + 1 === count || !Number.isFinite(values[i + 1]))) {
			// A zero-length stroke with round caps draws a dot. Batch all dots into one SVG path.
			isolated.push(`M${point}h0`);
		} else {
			parts.push(`${drawing ? "L" : "M"}${point}`);
		}
		drawing = true;
		lastX = x;
		lastY = y;
		lastValue = val;
		finiteCount += 1;
		lastIndex = i;
	}

	if (finiteCount === 0 || !Number.isFinite(lastValue)) return null;
	return { path: parts.join(" "), isolated: isolated.join(" "), lastX, lastY, lastValue, finiteCount, lastIndex };
}

export function MacroMiniChart({
	title,
	ariaLabel,
	dates,
	dateAxisRef,
	series,
	band = null,
	zeroLine = false,
	height = 180,
	emptyMessage = "当前时点暂无序列数据",
	className,
}: MacroMiniChartProps) {
	const titleId = useId();
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [containerWidth, setContainerWidth] = useState(VIEW_WIDTH);
	const viewWidth = Math.max(MIN_VIEW_WIDTH, containerWidth);
	const plotW = viewWidth - PAD_LEFT - PAD_RIGHT;
	const plotH = Math.max(80, height - PAD_TOP - PAD_BOTTOM);

	const computed = useMemo(() => {
		const leftSeries = series.filter((s) => (s.axis ?? "left") === "left");
		const rightSeries = series.filter((s) => s.axis === "right");
		const leftValues = leftSeries.flatMap((s) => s.values.filter((v): v is number => v !== null && Number.isFinite(v)));
		const rightValues = rightSeries.flatMap((s) =>
			s.values.filter((v): v is number => v !== null && Number.isFinite(v)),
		);
		const totalFinite = leftValues.length + rightValues.length;
		if (totalFinite === 0 || dates.length === 0) return null;

		const leftDomain = domainFor(leftValues, zeroLine, band);
		const rightDomain = rightValues.length > 0 ? domainFor(rightValues, false, null) : leftDomain;

		const renderedSeries = series
			.map((s) => {
				const dom = s.axis === "right" ? rightDomain : leftDomain;
				const built = buildPath(s.values, dates.length, { width: plotW, height: plotH }, dom);
				if (!built) return null;
				return { spec: s, ...built };
			})
			.filter((item): item is NonNullable<typeof item> => item !== null);

		const mapLeftY = (v: number) => PAD_TOP + ((leftDomain[1] - v) / (leftDomain[1] - leftDomain[0] || 1)) * plotH;

		const leftFormat = leftSeries[0]?.formatValue;
		return {
			leftDomain,
			rightDomain,
			hasRightAxis: rightValues.length > 0,
			renderedSeries,
			mapLeftY,
			leftFormat,
		};
	}, [series, dates.length, zeroLine, band, plotW, plotH]);

	const hasPlot = computed !== null && computed.renderedSeries.length > 0;
	useEffect(() => {
		if (!hasPlot) return;
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const next = Math.round(el.getBoundingClientRect().width);
			if (next >= 180) setContainerWidth(next);
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, [hasPlot]);

	if (!computed || computed.renderedSeries.length === 0) {
		return (
			<div
				data-slot="macro-mini-chart"
				className={cn(
					"flex h-36 items-center justify-center rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) px-3 text-xs text-(--color-foreground-tertiary)",
					className,
				)}
			>
				{emptyMessage}
			</div>
		);
	}

	const firstDate = dates[0] ?? "";
	const lastDate = dates.at(-1) ?? "";
	const bandYTop = band ? computed.mapLeftY(band.high) : null;
	const bandYBottom = band ? computed.mapLeftY(band.low) : null;
	const bandYMid = band && band.mid !== null && band.mid !== undefined ? computed.mapLeftY(band.mid) : null;
	const zeroY = zeroLine && computed.leftDomain[0] <= 0 && computed.leftDomain[1] >= 0 ? computed.mapLeftY(0) : null;
	const endLabelYs = spreadEndLabels(
		computed.renderedSeries.map((item) => item.lastY + 4),
		END_LABEL_MIN_GAP,
		PAD_TOP + 10,
		PAD_TOP + plotH - 4,
	);

	return (
		<div ref={containerRef} data-slot="macro-mini-chart" className={cn("w-full min-w-0", className)}>
			<svg
				role="img"
				aria-label={ariaLabel}
				width={viewWidth}
				height={height}
				viewBox={`0 0 ${viewWidth} ${height}`}
				className="block overflow-visible"
			>
				<title id={titleId}>{title}</title>

				{/* Horizontal guide lines */}
				<line
					x1={PAD_LEFT}
					y1={PAD_TOP}
					x2={PAD_LEFT + plotW}
					y2={PAD_TOP}
					stroke="var(--chart-grid)"
					strokeWidth={1}
				/>
				<line
					ref={dateAxisRef}
					x1={PAD_LEFT}
					y1={PAD_TOP + plotH}
					x2={PAD_LEFT + plotW}
					y2={PAD_TOP + plotH}
					stroke="var(--chart-axis-line)"
					strokeWidth={1}
				/>

				{/* Optional 20%/50%/80% percentile band */}
				{band && bandYTop !== null && bandYBottom !== null && (
					<g data-testid="macro-mini-chart-band">
						<rect
							x={PAD_LEFT}
							y={Math.min(bandYTop, bandYBottom)}
							width={plotW}
							height={Math.max(1, Math.abs(bandYBottom - bandYTop))}
							fill="var(--brand-accent)"
							fillOpacity={0.09}
						/>
						{bandYMid !== null && (
							<line
								x1={PAD_LEFT}
								y1={bandYMid}
								x2={PAD_LEFT + plotW}
								y2={bandYMid}
								stroke="var(--chart-axis-text)"
								strokeDasharray="3 3"
								strokeWidth={1}
							/>
						)}
					</g>
				)}

				{/* Optional zero axis */}
				{zeroY !== null && (
					<line
						x1={PAD_LEFT}
						y1={zeroY}
						x2={PAD_LEFT + plotW}
						y2={zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth={1}
					/>
				)}

				{/* Left axis min/max labels */}
				<text
					x={PAD_LEFT - 6}
					y={PAD_TOP + 8}
					textAnchor="end"
					fill="var(--chart-axis-text)"
					fontSize={12}
					className="font-data"
				>
					{computed.leftFormat ? computed.leftFormat(computed.leftDomain[1]) : computed.leftDomain[1].toFixed(2)}
				</text>
				<text
					x={PAD_LEFT - 6}
					y={PAD_TOP + plotH}
					textAnchor="end"
					fill="var(--chart-axis-text)"
					fontSize={12}
					className="font-data"
				>
					{computed.leftFormat ? computed.leftFormat(computed.leftDomain[0]) : computed.leftDomain[0].toFixed(2)}
				</text>

				{/* Series polylines & explicit single-point dots (SVG ignores 1-point M-only paths) */}
				{computed.renderedSeries.map((item) =>
					item.finiteCount === 1 ? (
						<g key={item.spec.id}>
							<circle
								data-testid={`macro-mini-chart-dot-${item.spec.id}`}
								data-series-id={item.spec.id}
								cx={item.lastX}
								cy={item.lastY}
								r={3.5}
								fill={item.spec.color}
							/>
							<text
								data-testid={`macro-mini-chart-single-point-${item.spec.id}`}
								x={Math.min(PAD_LEFT + plotW - 4, Math.max(PAD_LEFT + 4, item.lastX))}
								y={Math.max(PAD_TOP + 10, item.lastY - 8)}
								textAnchor={item.lastX > PAD_LEFT + plotW * 0.65 ? "end" : "start"}
								fill={item.spec.color}
								fontSize={12}
								className="font-data"
							>
								单点 · {dates[item.lastIndex] ?? lastDate} · 暂无趋势
							</text>
						</g>
					) : (
						<g key={item.spec.id}>
							{item.isolated && (
								<path
									data-isolated={item.spec.id}
									d={item.isolated}
									fill="none"
									stroke={item.spec.color}
									strokeWidth={5}
									strokeLinecap="round"
								/>
							)}
							{item.path && (
								<path
									data-series-id={item.spec.id}
									d={item.path}
									fill="none"
									stroke={item.spec.color}
									strokeWidth={1.75}
									strokeDasharray={strokeDashArray(item.spec.lineStyle)}
									strokeLinejoin="round"
									strokeLinecap="round"
								/>
							)}
						</g>
					),
				)}

				{/* Right-end direct labels + terminal values, spread so they never overlap */}
				{computed.renderedSeries.map((item, idx) => {
					const format = item.spec.formatEndValue ?? item.spec.formatValue;
					const formatted = format ? format(item.lastValue) : item.lastValue.toFixed(2);
					return (
						<text
							key={`end-${item.spec.id}`}
							data-testid={`macro-mini-chart-end-label-${item.spec.id}`}
							x={PAD_LEFT + plotW + 6}
							y={endLabelYs[idx]}
							fill={item.spec.color}
							fontSize={12}
							className="font-data"
						>
							{item.spec.label} {item.lastIndex === dates.length - 1 ? formatted : "—"}
						</text>
					);
				})}

				{/* Date axis endpoints */}
				<text x={PAD_LEFT} y={height - 6} fill="var(--chart-axis-text)" fontSize={12} className="font-data">
					{firstDate}
				</text>
				<text
					x={PAD_LEFT + plotW}
					y={height - 6}
					textAnchor="end"
					fill="var(--chart-axis-text)"
					fontSize={12}
					className="font-data"
				>
					{lastDate}
				</text>
			</svg>
		</div>
	);
}
