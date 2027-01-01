import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import { resolveRovingChartIndex } from "./roving-focus";
import { computeHistogramBins, createLinearScale } from "./scales";

export interface FatTailHistogramProps {
	/** Daily portfolio returns in decimal form (e.g. `-0.024` for `-2.4%`). */
	readonly returns: readonly number[];
	/** 95% VaR threshold in decimal (negative, e.g. `-0.021`). */
	readonly var95?: number | null;
	/** 99% CVaR / Expected Shortfall in decimal (negative, e.g. `-0.034`). */
	readonly cvar99?: number | null;
	/** Optional Cornish-Fisher modified VaR threshold in decimal. */
	readonly cornishFisherVar95?: number | null;
	readonly height?: number;
	readonly emptyMessage?: string;
	readonly className?: string;
}

const DEFAULT_VIEW_W = 540;
const PAD_L = 12;
const PAD_R = 12;
const PAD_T = 8;
const PAD_B = 24;

/**
 * 120-day Cornish-Fisher / 99% CVaR fat-tail return distribution histogram
 * powered by `d3-scale` + `d3-array`, with strictly 20 equal-width buckets,
 * full-column hit targets on zero-count buckets, DOM-synced roving keyboard focus
 * (`ArrowLeft`/`ArrowRight`/`Home`/`End`), and CSS-native >=12px labels (no SVG downscale).
 */
export function FatTailHistogram({
	returns,
	var95 = null,
	cvar99 = null,
	cornishFisherVar95 = null,
	height = 176,
	emptyMessage = "有效历史日收益样本不足，暂无法绘制肥尾分布直方图。",
	className,
}: FatTailHistogramProps) {
	const [activeBinIdx, setActiveBinIdx] = useState<number>(0);
	const [containerWidth, setContainerWidth] = useState<number>(DEFAULT_VIEW_W);
	const containerRef = useRef<HTMLDivElement | null>(null);
	const bucketRefs = useRef<(SVGGElement | null)[]>([]);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			if (w > 120) setContainerWidth(Math.round(w));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const bins = useMemo(() => computeHistogramBins(returns, 20), [returns]);
	const plotH = Math.max(72, height - PAD_T - PAD_B - 40);
	const viewW = Math.max(240, containerWidth);
	const plotW = viewW - PAD_L - PAD_R;

	const layout = useMemo(() => {
		const first = bins[0];
		const last = bins.at(-1);
		if (!first || !last) return null;
		const minVal = Math.min(first.x0, var95 ?? first.x0, cvar99 ?? first.x0, cornishFisherVar95 ?? first.x0);
		const maxVal = Math.max(last.x1, 0.005);
		const maxCount = Math.max(...bins.map((b) => b.count), 1);

		const xScale = createLinearScale({ domain: [minVal, maxVal], range: [PAD_L, PAD_L + plotW] });
		const yScale = createLinearScale({ domain: [0, maxCount], range: [PAD_T + plotH, PAD_T] });
		return { xScale, yScale, maxCount, firstX0: first.x0, lastX1: last.x1 };
	}, [bins, var95, cvar99, cornishFisherVar95, plotW, plotH]);

	if (!layout || bins.length === 0) {
		return (
			<div
				data-testid="fat-tail-histogram-empty"
				className={cn(
					"flex items-center justify-center border border-(--border-subtle) bg-(--surface-canvas) px-3 py-6 text-xs text-(--text-tertiary)",
					className,
				)}
			>
				{emptyMessage}
			</div>
		);
	}

	const clampedIdx = Math.max(0, Math.min(bins.length - 1, activeBinIdx));
	const focusedBin = bins[clampedIdx];
	const zeroX = layout.xScale(0);
	const zeroLabelX = Math.max(PAD_L + 44, Math.min(PAD_L + plotW - 44, zeroX));
	const var95X = var95 !== null && Number.isFinite(var95) ? layout.xScale(var95) : null;
	const cvar99X = cvar99 !== null && Number.isFinite(cvar99) ? layout.xScale(cvar99) : null;
	const cfVarX =
		cornishFisherVar95 !== null && Number.isFinite(cornishFisherVar95) ? layout.xScale(cornishFisherVar95) : null;

	const selectAndFocus = (nextIdx: number) => {
		const targetIdx = Math.max(0, Math.min(bins.length - 1, nextIdx));
		setActiveBinIdx(targetIdx);
		const targetEl = bucketRefs.current[targetIdx];
		if (targetEl) {
			targetEl.focus({ preventScroll: true });
		}
	};

	return (
		<div
			ref={containerRef}
			data-slot="fat-tail-histogram"
			data-testid="fat-tail-histogram"
			className={cn("space-y-1", className)}
		>
			{/* Native CSS >=12px VaR/CVaR legend strip (never downscaled by SVG viewBox) */}
			<div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-xs text-(--text-tertiary)">
				<span>120 日组合日收益肥尾分布（20 桶，←/→ 逐桶查看）</span>
				<span className="flex flex-wrap items-center gap-x-2.5 font-tabular">
					{var95 !== null && Number.isFinite(var95) && (
						<span className="text-(--status-warn-fg)">VaR95 {(var95 * 100).toFixed(2)}%</span>
					)}
					{cvar99 !== null && Number.isFinite(cvar99) && (
						<span className="text-(--status-danger-fg)">CVaR99 {(cvar99 * 100).toFixed(2)}%</span>
					)}
				</span>
			</div>

			<svg
				viewBox={`0 0 ${viewW} ${PAD_T + plotH + PAD_B}`}
				width="100%"
				height={PAD_T + plotH + PAD_B}
				aria-label="120日肥尾收益分布与VaR/CVaR直方图"
				className="block w-full select-none"
			>
				{/* Baseline */}
				<line
					x1={PAD_L}
					y1={PAD_T + plotH}
					x2={PAD_L + plotW}
					y2={PAD_T + plotH}
					stroke="var(--border-default)"
					strokeWidth="1"
				/>
				{/* Zero return vertical reference */}
				{zeroX >= PAD_L && zeroX <= PAD_L + plotW && (
					<line
						x1={zeroX}
						y1={PAD_T}
						x2={zeroX}
						y2={PAD_T + plotH}
						stroke="var(--chart-zero-line)"
						strokeWidth="1"
						strokeDasharray="3 3"
					/>
				)}

				{/* Histogram bars (full-column hit target & DOM-synced roving focus for all 20 buckets including count=0) */}
				<g role="listbox" aria-label="肥尾收益分布区间列表">
					{bins.map((bucket, idx) => {
						const x0 = layout.xScale(bucket.x0);
						const x1 = layout.xScale(bucket.x1);
						const colW = Math.max(2, x1 - x0);
						const barW = Math.max(2, colW - 1.5);
						const barTop = layout.yScale(bucket.count);
						const barH = bucket.count > 0 ? Math.max(2, PAD_T + plotH - barTop) : 0;
						const inLeftTail = var95 !== null && bucket.midpoint <= var95;
						const isFocused = idx === clampedIdx;
						return (
							<g
								key={`${bucket.x0.toFixed(6)}-${bucket.x1.toFixed(6)}`}
								ref={(el) => {
									bucketRefs.current[idx] = el;
								}}
								tabIndex={isFocused ? 0 : -1}
								role="option"
								aria-selected={isFocused}
								aria-label={`收益区间 ${(bucket.x0 * 100).toFixed(2)}% 至 ${(bucket.x1 * 100).toFixed(2)}%，共 ${bucket.count} 天`}
								data-testid={`fat-tail-bin-${idx}`}
								data-tail={inLeftTail ? "left" : "body"}
								data-count={bucket.count}
								className="cursor-pointer outline-none"
								onClick={() => selectAndFocus(idx)}
								onFocus={() => setActiveBinIdx(idx)}
								onKeyDown={(event) => {
									const next = resolveRovingChartIndex(idx, event.key, bins.length);
									if (next !== null) {
										event.preventDefault();
										selectAndFocus(next);
									}
								}}
							>
								{/* Full-column transparent hit target so zero-count buckets are clickable & focusable */}
								<rect
									x={x0}
									y={PAD_T}
									width={colW}
									height={plotH}
									fill={isFocused ? "var(--interaction-selected-bg)" : "transparent"}
									fillOpacity={isFocused ? 0.35 : 0}
									stroke={isFocused ? "var(--border-focus)" : "none"}
									strokeWidth={isFocused ? 1.5 : 0}
								/>
								{barH > 0 && (
									<rect
										x={x0 + 0.75}
										y={barTop}
										width={barW}
										height={barH}
										rx="1"
										fill={inLeftTail ? "var(--status-warn-fg)" : "var(--brand-accent)"}
										fillOpacity={isFocused ? 0.95 : inLeftTail ? 0.75 : 0.55}
									/>
								)}
							</g>
						);
					})}
				</g>

				{/* 95% VaR rule */}
				{var95X !== null && (
					<line
						x1={var95X}
						y1={PAD_T - 2}
						x2={var95X}
						y2={PAD_T + plotH}
						stroke="var(--status-warn-fg)"
						strokeWidth="1.5"
					/>
				)}

				{/* Cornish-Fisher VaR rule */}
				{cfVarX !== null && (
					<line
						x1={cfVarX}
						y1={PAD_T}
						x2={cfVarX}
						y2={PAD_T + plotH}
						stroke="var(--account-manual-fg)"
						strokeWidth="1.25"
						strokeDasharray="4 2"
					/>
				)}

				{/* 99% CVaR rule */}
				{cvar99X !== null && (
					<line
						x1={cvar99X}
						y1={PAD_T - 2}
						x2={cvar99X}
						y2={PAD_T + plotH}
						stroke="var(--status-danger-fg)"
						strokeWidth="1.5"
						strokeDasharray="2 2"
					/>
				)}
				{/* 1:1 scaled >=12px X-axis tick labels (no inline CSS style) */}
				<text
					x={PAD_L}
					y={PAD_T + plotH + 16}
					textAnchor="start"
					fontSize={12}
					fill="var(--text-tertiary)"
					className="font-tabular"
				>
					{(layout.firstX0 * 100).toFixed(1)}%
				</text>
				<text
					x={zeroLabelX}
					y={PAD_T + plotH + 16}
					textAnchor="middle"
					fontSize={12}
					fill="var(--text-tertiary)"
					className="font-tabular"
				>
					0%
				</text>
				<text
					x={PAD_L + plotW}
					y={PAD_T + plotH + 16}
					textAnchor="end"
					fontSize={12}
					fill="var(--text-tertiary)"
					className="font-tabular"
				>
					{(layout.lastX1 * 100).toFixed(1)}%
				</text>
			</svg>

			{/* Readout placed BELOW the chart so Tab exits cleanly in 1 stop after reading */}
			{focusedBin && (
				<div
					data-testid="fat-tail-histogram-readout"
					aria-live="polite"
					className="flex flex-wrap items-center justify-between gap-2 text-xs font-tabular text-(--text-primary)"
				>
					<span>
						第 {clampedIdx + 1} / {bins.length} 桶 · 区间 {(focusedBin.x0 * 100).toFixed(2)}% ~{" "}
						{(focusedBin.x1 * 100).toFixed(2)}%
					</span>
					<span>{focusedBin.count} 交易日</span>
				</div>
			)}
		</div>
	);
}
