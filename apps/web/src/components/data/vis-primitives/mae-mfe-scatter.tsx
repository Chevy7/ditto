import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import { resolveRovingChartIndex } from "./roving-focus";
import { computeZeroAlignedExtent, createLinearScale } from "./scales";

export interface MaeMfeScatterPoint {
	readonly id: string;
	readonly label: string;
	/** Maximum Adverse Excursion % (e.g. `-1.8` or `1.8`, normalized to positive adverse magnitude). */
	readonly maePct: number;
	/** Maximum Favorable Excursion % (positive favorable magnitude). */
	readonly mfePct: number;
	/** Realized R-multiple or signed PnL % for color encoding (null when 1R unavailable). */
	readonly rMultiple: number | null;
	readonly tradeDate?: string;
}

export interface MaeMfeScatterPlotProps {
	readonly points: readonly MaeMfeScatterPoint[];
	readonly selectedId?: string | null;
	readonly onSelectPoint?: (point: MaeMfeScatterPoint, trigger: SVGCircleElement) => void;
	readonly height?: number;
	readonly emptyMessage?: string;
	readonly className?: string;
}

const VIEW_W = 460;
const MIN_VIEW_W = 260;
const PAD_L = 48;
const PAD_R = 16;
const PAD_T = 18;
const PAD_B = 30;

/**
 * Non-time-axis quantitative scatter plot powered by `d3-scale`:
 * T+0 5m MAE (Maximum Adverse Excursion) vs MFE (Maximum Favorable Excursion),
 * color-encoded by realized 1R outcome with keyboard `←/→` roving point focus.
 */
export function MaeMfeScatterPlot({
	points,
	selectedId,
	onSelectPoint,
	height = 220,
	emptyMessage = "暂无 T+0 5 分钟偏移样本，成交回放完整后自动生成 MAE / MFE 散点图。",
	className,
}: MaeMfeScatterPlotProps) {
	const [internalIdx, setInternalIdx] = useState(0);
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [containerWidth, setContainerWidth] = useState(VIEW_W);
	const hasPoints = points.length > 0;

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

	const viewW = Math.max(MIN_VIEW_W, containerWidth);
	const plotW = viewW - PAD_L - PAD_R;
	const plotH = Math.max(100, height - PAD_T - PAD_B);

	const activeIdx = useMemo(() => {
		if (selectedId) {
			const idx = points.findIndex((p) => p.id === selectedId);
			if (idx >= 0) return idx;
		}
		return Math.max(0, Math.min(points.length - 1, internalIdx));
	}, [points, selectedId, internalIdx]);

	const scales = useMemo(() => {
		if (points.length === 0) return null;
		const maes = points.map((p) => Math.abs(p.maePct));
		const mfes = points.map((p) => Math.max(0, p.mfePct));
		const [, maxX] = computeZeroAlignedExtent(maes, { includeZero: true, padRatio: 0.12 });
		const [, maxY] = computeZeroAlignedExtent(mfes, { includeZero: true, padRatio: 0.12 });
		const maxAxis = Math.max(maxX, maxY, 0.5);
		return {
			xScale: createLinearScale({ domain: [0, maxAxis], range: [PAD_L, PAD_L + plotW] }),
			yScale: createLinearScale({ domain: [0, maxAxis], range: [PAD_T + plotH, PAD_T] }),
			maxAxis,
		};
	}, [points, plotW, plotH]);

	if (!scales || points.length === 0) {
		return (
			<div
				data-testid="mae-mfe-scatter-empty"
				className={cn(
					"flex items-center justify-center border border-(--border-subtle) bg-(--surface-canvas) px-3 py-8 text-xs text-(--text-tertiary)",
					className,
				)}
			>
				{emptyMessage}
			</div>
		);
	}

	const focused = points[activeIdx];
	// Returning focus after closing a replay must not open it again.
	const selectIdx = (idx: number, point: SVGCircleElement) => {
		point.focus({ preventScroll: true });
		setInternalIdx(idx);
		const pt = points[idx];
		if (pt) onSelectPoint?.(pt, point);
	};

	return (
		<div
			ref={containerRef}
			data-slot="mae-mfe-scatter"
			data-testid="mae-mfe-scatter"
			className={cn("min-w-0 space-y-1.5", className)}
		>
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs text-(--text-tertiary)">
				<span>T+0 5m MAE / MFE 偏移分布（虚线为 MFE = MAE 等效线）</span>
				{focused && (
					<span
						data-testid="mae-mfe-readout"
						className="whitespace-nowrap font-data tabular-nums text-(--text-primary)"
					>
						{focused.label} · MAE {Math.abs(focused.maePct).toFixed(2)}% · MFE {focused.mfePct.toFixed(2)}% ·{" "}
						{focused.rMultiple === null
							? "R 待补"
							: focused.rMultiple >= 0
								? `+${focused.rMultiple.toFixed(2)}R`
								: `${focused.rMultiple.toFixed(2)}R`}
					</span>
				)}
			</div>
			<div className="overflow-x-auto">
				<svg
					width={viewW}
					height={height}
					viewBox={`0 0 ${viewW} ${height}`}
					aria-label="T+0 5m MAE 与 MFE 盘中偏移散点图"
					className="block select-none"
				>
					{/* Axes */}
					<line
						x1={PAD_L}
						y1={PAD_T + plotH}
						x2={PAD_L + plotW}
						y2={PAD_T + plotH}
						stroke="var(--border-default)"
						strokeWidth="1"
					/>
					<line x1={PAD_L} y1={PAD_T} x2={PAD_L} y2={PAD_T + plotH} stroke="var(--border-default)" strokeWidth="1" />

					{/* Diagonal MFE = MAE parity line */}
					<line
						x1={scales.xScale(0)}
						y1={scales.yScale(0)}
						x2={scales.xScale(scales.maxAxis)}
						y2={scales.yScale(scales.maxAxis)}
						stroke="var(--chart-zero-line)"
						strokeWidth="1"
						strokeDasharray="4 3"
					/>

					{/* Points */}
					<g role="listbox" aria-label="MAE/MFE 交易散点列表">
						{points.map((pt, idx) => {
							const cx = scales.xScale(Math.abs(pt.maePct));
							const cy = scales.yScale(Math.max(0, pt.mfePct));
							const isSelected = idx === activeIdx;
							const fill =
								pt.rMultiple === null
									? "var(--text-tertiary)"
									: pt.rMultiple > 0
										? "var(--market-up-fg)"
										: pt.rMultiple < 0
											? "var(--market-down-fg)"
											: "var(--text-tertiary)";
							return (
								<circle
									key={pt.id}
									cx={cx}
									cy={cy}
									r={isSelected ? 6 : 4.25}
									tabIndex={isSelected ? 0 : -1}
									role="option"
									aria-selected={isSelected}
									aria-label={`${pt.label} MAE ${Math.abs(pt.maePct).toFixed(2)}% MFE ${pt.mfePct.toFixed(2)}%`}
									data-testid={`mae-mfe-point-${pt.id}`}
									fill={fill}
									fillOpacity={isSelected ? 1 : 0.78}
									stroke={isSelected ? "var(--border-focus)" : "var(--surface-panel-base)"}
									strokeWidth={isSelected ? 2 : 1}
									onClick={(event) => selectIdx(idx, event.currentTarget)}
									onKeyDown={(event) => {
										if (event.key === "Enter" || event.key === " ") {
											event.preventDefault();
											selectIdx(idx, event.currentTarget);
											return;
										}
										const next = resolveRovingChartIndex(idx, event.key, points.length);
										if (next === null) return;
										event.preventDefault();
										const target = event.currentTarget.parentElement?.querySelectorAll("circle")[next];
										if (target) selectIdx(next, target);
									}}
								/>
							);
						})}
					</g>

					{/* Axis labels */}
					<text x={PAD_L + plotW / 2} y={height - 6} textAnchor="middle" fontSize="12" fill="var(--text-tertiary)">
						最大不利偏移 MAE (%)
					</text>
					<text
						x={PAD_L - 6}
						y={PAD_T + 8}
						textAnchor="end"
						fontSize="12"
						fill="var(--text-tertiary)"
						className="font-data tabular-nums"
					>
						{scales.maxAxis.toFixed(1)}%
					</text>
					<text
						x={PAD_L - 6}
						y={PAD_T + plotH}
						textAnchor="end"
						fontSize="12"
						fill="var(--text-tertiary)"
						className="font-data tabular-nums"
					>
						0%
					</text>
					<text
						x={PAD_L + plotW}
						y={PAD_T + plotH + 14}
						textAnchor="end"
						fontSize="12"
						fill="var(--text-tertiary)"
						className="font-data tabular-nums"
					>
						{scales.maxAxis.toFixed(1)}%
					</text>
				</svg>
			</div>
		</div>
	);
}
