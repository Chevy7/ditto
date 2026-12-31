import { useEffect, useMemo, useRef, useState } from "react";
import { resolveRovingChartIndex } from "./roving-focus";
import { buildLinePath, computeZeroAlignedExtent, createBandScale, createLinearScale } from "./scales";

export interface CapacityDecayPoint {
	readonly capitalCny: number;
	readonly annualReturnPct: number;
	readonly sharpe: number;
	readonly maxDrawdownPct: number;
	readonly costDragPct: number;
	readonly advCappedOrders: number;
}

export interface CapacityDecayChartProps {
	readonly points: readonly CapacityDecayPoint[];
	readonly height?: number;
	readonly testId?: string;
}

function formatCapitalLabel(capitalCny: number): string {
	if (capitalCny >= 100_000_000) {
		return `${(capitalCny / 100_000_000).toFixed(capitalCny % 100_000_000 === 0 ? 0 : 1)}亿`;
	}
	return `${Math.round(capitalCny / 10_000).toLocaleString("zh-CN")}万`;
}

const DEFAULT_WIDTH = 520;
const MIN_WIDTH = 280;

/**
 * Non-time-axis AUM capacity decay curve built on d3-scale.
 * X-axis: discrete capital tiers (e.g. 50万 / 500万 / 2,000万);
 * Left Y-axis: annualized return (%) & cost drag bars (%);
 * Right annotation: Sharpe ratio per tier.
 */
export function CapacityDecayChart({ points, height = 188, testId = "capacity-decay-chart" }: CapacityDecayChartProps) {
	const [activeIndex, setActiveIndex] = useState<number>(0);
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [containerWidth, setContainerWidth] = useState<number>(DEFAULT_WIDTH);

	const sorted = useMemo(() => [...points].sort((a, b) => a.capitalCny - b.capitalCny), [points]);
	const hasPoints = sorted.length > 0;

	useEffect(() => {
		if (!hasPoints) return;
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const next = Math.round(el.getBoundingClientRect().width);
			if (next >= 160) setContainerWidth(next);
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, [hasPoints]);

	const width = Math.max(MIN_WIDTH, containerWidth);
	const padLeft = 48;
	const padRight = 24;
	const padTop = 20;
	const padBottom = 34;

	const labels = useMemo(() => sorted.map((p) => formatCapitalLabel(p.capitalCny)), [sorted]);
	const xBand = useMemo(() => createBandScale(labels, [padLeft, width - padRight], 0.32), [labels, width]);

	const yExtent = useMemo(() => {
		const vals = sorted.flatMap((p) => [p.annualReturnPct, -Math.abs(p.costDragPct)]);
		return computeZeroAlignedExtent(vals, { includeZero: true, padRatio: 0.14 });
	}, [sorted]);

	const yScale = useMemo(
		() => createLinearScale({ domain: yExtent, range: [height - padBottom, padTop] }),
		[height, yExtent],
	);

	const linePath = useMemo(
		() =>
			buildLinePath(
				sorted,
				(pt) => (xBand(formatCapitalLabel(pt.capitalCny)) ?? padLeft) + xBand.bandwidth() / 2,
				(pt) => yScale(pt.annualReturnPct),
			),
		[sorted, xBand, yScale],
	);

	if (sorted.length === 0) return null;

	const safeIdx = Math.min(Math.max(activeIndex, 0), sorted.length - 1);
	const focused = sorted[safeIdx] ?? sorted[0];
	if (!focused) return null;
	const zeroY = yScale(0);
	const ticks = yScale.ticks(4);

	return (
		<div ref={containerRef} data-testid={testId} className="min-w-0 space-y-1.5">
			<div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
				<span className="font-medium text-(--text-primary)">资金容量衰减曲线（AUM → 净年化 / 费滑拖累）</span>
				<span className="whitespace-nowrap font-data tabular-nums text-(--text-secondary)">
					聚焦 {formatCapitalLabel(focused.capitalCny)}：年化 {focused.annualReturnPct >= 0 ? "+" : "−"}
					{Math.abs(focused.annualReturnPct).toFixed(2)}% · 夏普 {focused.sharpe.toFixed(2)} · 拖累{" "}
					{focused.costDragPct.toFixed(2)}%
				</span>
			</div>
			<div
				role="slider"
				tabIndex={0}
				aria-label="资金容量衰减曲线：不同资金规模对应的年化收益与费滑拖累"
				aria-valuemin={0}
				aria-valuemax={Math.max(0, sorted.length - 1)}
				aria-valuenow={safeIdx}
				aria-valuetext={`${formatCapitalLabel(focused.capitalCny)} 年化 ${focused.annualReturnPct.toFixed(2)}% 夏普 ${focused.sharpe.toFixed(2)}`}
				onKeyDown={(event) => {
					const next = resolveRovingChartIndex(safeIdx, event.key, sorted.length);
					if (next !== null) {
						event.preventDefault();
						setActiveIndex(next);
					}
				}}
				onClick={(event) => {
					const raw = (event.target as Element | null)?.closest?.("[data-cap-idx]")?.getAttribute("data-cap-idx");
					if (raw !== null && raw !== undefined) {
						const idx = Number(raw);
						if (Number.isInteger(idx) && idx >= 0 && idx < sorted.length) setActiveIndex(idx);
					}
				}}
				className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-(--border-focus)"
			>
				<svg
					width={width}
					height={height}
					viewBox={`0 0 ${width} ${height}`}
					aria-hidden="true"
					className="block overflow-visible"
				>
					{ticks.map((tick) => {
						const ty = yScale(tick);
						return (
							<g key={tick}>
								<line
									x1={padLeft}
									x2={width - padRight}
									y1={ty}
									y2={ty}
									stroke={tick === 0 ? "var(--border-strong)" : "var(--border-subtle)"}
									strokeDasharray={tick === 0 ? undefined : "2 3"}
									strokeWidth={1}
								/>
								<text
									x={padLeft - 6}
									y={ty + 4}
									textAnchor="end"
									fontSize={12}
									className="fill-(--text-tertiary) font-data"
								>
									{tick.toFixed(0)}%
								</text>
							</g>
						);
					})}

					{sorted.map((pt, idx) => {
						const label = formatCapitalLabel(pt.capitalCny);
						const bx = xBand(label) ?? padLeft;
						const bw = xBand.bandwidth();
						const cx = bx + bw / 2;
						const dragHeight = Math.max(0, yScale(-Math.abs(pt.costDragPct)) - zeroY);
						const cy = yScale(pt.annualReturnPct);
						const isFocused = idx === safeIdx;
						return (
							<g key={pt.capitalCny} data-cap-idx={idx} className="cursor-pointer">
								{dragHeight > 0 && (
									<rect
										x={bx + bw * 0.22}
										y={zeroY}
										width={bw * 0.56}
										height={dragHeight}
										fill="var(--status-warn-fg)"
										fillOpacity={isFocused ? 0.55 : 0.3}
										rx={2}
									/>
								)}
								<circle
									cx={cx}
									cy={cy}
									r={isFocused ? 5 : 3.5}
									fill="var(--brand-accent)"
									stroke="var(--surface-panel-base)"
									strokeWidth={1.5}
								/>
								<text
									x={cx}
									y={cy - 9}
									textAnchor="middle"
									fontSize={12}
									className="fill-(--text-primary) font-data font-medium"
								>
									SR {pt.sharpe.toFixed(2)}
								</text>
								<text
									x={cx}
									y={height - 10}
									textAnchor="middle"
									fontSize={12}
									className={`font-data ${isFocused ? "fill-(--text-primary) font-semibold" : "fill-(--text-secondary)"}`}
								>
									{label}
								</text>
							</g>
						);
					})}

					{linePath && <path d={linePath} fill="none" stroke="var(--brand-accent)" strokeWidth={2} />}
				</svg>
			</div>
		</div>
	);
}
