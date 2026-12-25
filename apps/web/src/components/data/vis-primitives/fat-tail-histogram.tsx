import { useMemo, useState } from "react";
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

const VIEW_W = 540;
const PAD_L = 38;
const PAD_R = 16;
const PAD_T = 22;
const PAD_B = 28;

/**
 * 120-day Cornish-Fisher / 99% CVaR fat-tail return distribution histogram
 * powered by `d3-scale` + `d3-array`, with native `<rect>` roving keyboard focus (`←/→`).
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

	const bins = useMemo(() => computeHistogramBins(returns, 20), [returns]);
	const plotH = Math.max(80, height - PAD_T - PAD_B);
	const plotW = VIEW_W - PAD_L - PAD_R;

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
	const var95X = var95 !== null && Number.isFinite(var95) ? layout.xScale(var95) : null;
	const cvar99X = cvar99 !== null && Number.isFinite(cvar99) ? layout.xScale(cvar99) : null;
	const cfVarX =
		cornishFisherVar95 !== null && Number.isFinite(cornishFisherVar95) ? layout.xScale(cornishFisherVar95) : null;

	return (
		<div data-slot="fat-tail-histogram" data-testid="fat-tail-histogram" className={cn("space-y-1.5", className)}>
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs text-(--text-tertiary)">
				<span>120 日组合日收益肥尾分布（聚焦后 ←/→ 逐桶查看）</span>
				{focusedBin && (
					<span data-testid="fat-tail-histogram-readout" className="font-tabular text-(--text-primary)">
						区间 {(focusedBin.x0 * 100).toFixed(2)}% ~ {(focusedBin.x1 * 100).toFixed(2)}% · {focusedBin.count} 交易日
					</span>
				)}
			</div>
			<svg
				viewBox={`0 0 ${VIEW_W} ${height}`}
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

				{/* Histogram bars (each rect is its own hit target & roving focus stop) */}
				<g role="listbox" aria-label="肥尾收益分布区间列表">
					{bins.map((bucket, idx) => {
						const x0 = layout.xScale(bucket.x0);
						const x1 = layout.xScale(bucket.x1);
						const barW = Math.max(2, x1 - x0 - 1.5);
						const barTop = layout.yScale(bucket.count);
						const barH = Math.max(bucket.count > 0 ? 2 : 0, PAD_T + plotH - barTop);
						const inLeftTail = var95 !== null && bucket.midpoint <= var95;
						const isFocused = idx === clampedIdx;
						return (
							<rect
								key={`${bucket.x0.toFixed(6)}-${bucket.x1.toFixed(6)}`}
								x={x0 + 0.75}
								y={barTop}
								width={barW}
								height={barH}
								rx="1"
								tabIndex={isFocused ? 0 : -1}
								role="option"
								aria-selected={isFocused}
								aria-label={`收益区间 ${(bucket.x0 * 100).toFixed(2)}% 至 ${(bucket.x1 * 100).toFixed(2)}%，共 ${bucket.count} 天`}
								data-testid={`fat-tail-bin-${idx}`}
								data-tail={inLeftTail ? "left" : "body"}
								fill={inLeftTail ? "var(--status-warn-fg)" : "var(--brand-accent)"}
								fillOpacity={isFocused ? 0.95 : inLeftTail ? 0.75 : 0.55}
								stroke={isFocused ? "var(--border-focus)" : "none"}
								strokeWidth={isFocused ? 1.5 : 0}
								onClick={() => setActiveBinIdx(idx)}
								onFocus={() => setActiveBinIdx(idx)}
								onKeyDown={(event) => {
									const next = resolveRovingChartIndex(idx, event.key, bins.length);
									if (next !== null) {
										event.preventDefault();
										setActiveBinIdx(next);
									}
								}}
							/>
						);
					})}
				</g>

				{/* 95% VaR rule */}
				{var95X !== null && var95 !== null && (
					<g>
						<line
							x1={var95X}
							y1={PAD_T - 4}
							x2={var95X}
							y2={PAD_T + plotH}
							stroke="var(--status-warn-fg)"
							strokeWidth="1.5"
						/>
						<text x={var95X + 3} y={PAD_T + 8} fontSize="12" fill="var(--status-warn-fg)" className="font-tabular">
							VaR95 {(var95 * 100).toFixed(2)}%
						</text>
					</g>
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
				{cvar99X !== null && cvar99 !== null && (
					<g>
						<line
							x1={cvar99X}
							y1={PAD_T - 4}
							x2={cvar99X}
							y2={PAD_T + plotH}
							stroke="var(--status-danger-fg)"
							strokeWidth="1.5"
							strokeDasharray="2 2"
						/>
						<text
							x={Math.max(PAD_L, cvar99X - 2)}
							y={PAD_T - 7}
							fontSize="12"
							fill="var(--status-danger-fg)"
							className="font-tabular"
						>
							CVaR99 {(cvar99 * 100).toFixed(2)}%
						</text>
					</g>
				)}

				{/* X-axis edge ticks */}
				<text x={PAD_L} y={height - 6} fontSize="12" fill="var(--text-tertiary)" className="font-tabular">
					{(layout.firstX0 * 100).toFixed(1)}%
				</text>
				<text
					x={zeroX}
					y={height - 6}
					textAnchor="middle"
					fontSize="12"
					fill="var(--text-tertiary)"
					className="font-tabular"
				>
					0%
				</text>
				<text
					x={PAD_L + plotW}
					y={height - 6}
					textAnchor="end"
					fontSize="12"
					fill="var(--text-tertiary)"
					className="font-tabular"
				>
					{(layout.lastX1 * 100).toFixed(1)}%
				</text>
			</svg>
		</div>
	);
}
