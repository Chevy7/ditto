import { useEffect, useMemo, useRef, useState } from "react";
import type { RollingRidgeFold } from "../api/factor-lab";

export interface RollingRidgeWeightsChartProps {
	readonly folds: readonly RollingRidgeFold[];
	readonly testId?: string;
}

const SERIES_COLORS = [
	"var(--chart-run-1)",
	"var(--chart-run-2)",
	"var(--chart-run-3)",
	"var(--chart-run-4)",
	"var(--chart-run-5)",
	"var(--chart-run-6)",
] as const;

const DEFAULT_WIDTH = 640;
const HEIGHT = 210;
const PAD_LEFT = 46;
const PAD_RIGHT = 18;
const PAD_TOP = 16;
const PAD_BOTTOM = 30;
const PLOT_H = HEIGHT - PAD_TOP - PAD_BOTTOM;

export function RollingRidgeWeightsChart({
	folds,
	testId = "factor-rolling-ridge-chart",
}: RollingRidgeWeightsChartProps) {
	const containerRef = useRef<HTMLElement | null>(null);
	const [chartWidth, setChartWidth] = useState(DEFAULT_WIDTH);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			if (w > 120) setChartWidth(Math.max(260, Math.round(w - 24)));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const plotW = chartWidth - PAD_LEFT - PAD_RIGHT;

	const chart = useMemo(() => {
		const factorNames = [...new Set(folds.flatMap((fold) => Object.keys(fold.weights)))];
		const allWeights = folds.flatMap((fold) =>
			factorNames.map((name) => fold.weights[name] ?? 0).filter((v) => Number.isFinite(v)),
		);
		const rawMin = allWeights.length > 0 ? Math.min(0, ...allWeights) : 0;
		const rawMax = allWeights.length > 0 ? Math.max(0.2, ...allWeights) : 1;
		const span = Math.max(0.1, rawMax - rawMin);
		const yMin = rawMin - span * 0.08;
		const yMax = rawMax + span * 0.08;

		const toX = (idx: number) =>
			folds.length <= 1 ? PAD_LEFT + plotW / 2 : PAD_LEFT + (idx / (folds.length - 1)) * plotW;
		const toY = (val: number) => PAD_TOP + ((yMax - val) / Math.max(1e-6, yMax - yMin)) * PLOT_H;

		const series = factorNames.map((name, idx) => {
			const color = SERIES_COLORS[idx % SERIES_COLORS.length] ?? SERIES_COLORS[0];
			const points = folds.map((fold, fIdx) => {
				const w = fold.weights[name] ?? 0;
				return {
					x: toX(fIdx),
					y: toY(w),
					weight: w,
					date: fold.effectiveDate,
					alpha: fold.alpha,
				};
			});
			const pathPoints = points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
			const latestWeight = points.at(-1)?.weight ?? 0;
			return { name, color, points, pathPoints, latestWeight };
		});

		const ticks = [yMin, (yMin + yMax) / 2, yMax].map((val) => ({
			val,
			y: toY(val),
			label: `${(val * 100).toFixed(0)}%`,
		}));

		return {
			series,
			ticks,
			zeroY: toY(0),
			showZeroLine: yMin < 0 && yMax > 0,
			xLabels: folds.map((fold, idx) => ({ date: fold.effectiveDate, x: toX(idx), alpha: fold.alpha })),
		};
	}, [folds, plotW]);

	if (folds.length === 0) {
		return null;
	}

	const labelStep = Math.max(1, Math.ceil(chart.xLabels.length / Math.max(3, Math.floor(plotW / 96))));

	return (
		<section
			ref={containerRef}
			aria-label="滚动岭回归时变因子权重曲线"
			data-testid={testId}
			className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h4 className="font-semibold text-(--color-foreground)">
					滚动岭回归 (Walk-Forward Ridge) 时变权重轨迹（{folds.length} 折）
				</h4>
				<div className="flex flex-wrap items-center gap-3">
					{chart.series.map((s) => (
						<span key={s.name} className="inline-flex items-center gap-1.5 font-mono text-(--color-foreground)">
							<svg width="14" height="6" viewBox="0 0 14 6" aria-hidden="true">
								<line x1="0" y1="3" x2="14" y2="3" stroke={s.color} strokeWidth="2.5" />
							</svg>
							<span>{s.name}</span>
							<span className="font-data text-(--color-foreground-secondary) tabular-nums">
								{(s.latestWeight * 100).toFixed(1)}%
							</span>
						</span>
					))}
				</div>
			</div>

			<svg
				viewBox={`0 0 ${chartWidth} ${HEIGHT}`}
				width="100%"
				height={HEIGHT}
				role="img"
				aria-label="Walk-Forward Ridge 各折因子权重变化曲线"
				className="block w-full rounded-(--radius-xs) bg-(--chart-bg)"
			>
				{chart.ticks.map((tick) => (
					<g key={tick.label}>
						<line
							x1={PAD_LEFT}
							y1={tick.y}
							x2={chartWidth - PAD_RIGHT}
							y2={tick.y}
							stroke="var(--chart-grid)"
							strokeWidth="1"
						/>
						<text
							x={PAD_LEFT - 6}
							y={tick.y + 3}
							textAnchor="end"
							fontSize="12"
							fill="var(--chart-axis-text)"
							className="font-data"
						>
							{tick.label}
						</text>
					</g>
				))}

				{chart.showZeroLine && (
					<line
						x1={PAD_LEFT}
						y1={chart.zeroY}
						x2={chartWidth - PAD_RIGHT}
						y2={chart.zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth="1"
						strokeDasharray="3 3"
					/>
				)}

				{chart.series.map((s) => (
					<g key={s.name}>
						{s.points.length > 1 && <polyline fill="none" stroke={s.color} strokeWidth="2" points={s.pathPoints} />}
						{s.points.map((pt) => (
							<circle key={`${s.name}-${pt.date}`} cx={pt.x} cy={pt.y} r="3.2" fill={s.color}>
								<title>{`${s.name} · ${pt.date}: ${(pt.weight * 100).toFixed(1)}% (α=${pt.alpha})`}</title>
							</circle>
						))}
					</g>
				))}

				{chart.xLabels.map((item, idx) => {
					if (idx % labelStep !== 0 && idx !== chart.xLabels.length - 1) return null;
					return (
						<text
							key={item.date}
							x={item.x}
							y={HEIGHT - 8}
							textAnchor="middle"
							fontSize="12"
							fill="var(--chart-axis-text)"
							className="font-data"
						>
							{item.date}
						</text>
					);
				})}
			</svg>

			<div className="flex flex-wrap items-center gap-2 font-data text-xs text-(--color-foreground-secondary) tabular-nums">
				<span>各折交叉验证正则 α：</span>
				{folds.slice(-6).map((fold) => (
					<span
						key={fold.effectiveDate}
						className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5"
					>
						{fold.effectiveDate} α={fold.alpha}
					</span>
				))}
			</div>
		</section>
	);
}
