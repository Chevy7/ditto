import { useEffect, useMemo, useRef, useState } from "react";
import { CorrelationMatrixGrid } from "@/components/data";
import { describeApiError } from "@/lib/api-error-text";
import type {
	PortfolioWeightingMode,
	RollingCorrelationResponse,
	StrategyPortfolioAnalyticsResponse,
	StrategyPortfolioResponse,
} from "../api/strategy-portfolios";

export const WEIGHTING_LABELS: Readonly<Record<PortfolioWeightingMode, string>> = {
	fixed: "固定配权",
	inverse_vol: "反波动率加权 (Inv-Vol)",
	risk_parity: "风险平价 (ERC)",
};

export function formatPct(val: number, digits = 1): string {
	return `${(val * 100).toFixed(digits)}%`;
}

export function formatSignedPct(val: number, digits = 1): string {
	return `${val >= 0 ? "+" : "−"}${Math.abs(val * 100).toFixed(digits)}%`;
}

function RollingCorrelationChart({ points }: { readonly points: readonly RollingCorrelationResponse[] }) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [chartWidth, setChartWidth] = useState(520);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			if (w > 120) setChartWidth(Math.max(240, Math.round(w)));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const H = 148;
	const PAD_L = 36;
	const PAD_R = 14;
	const PAD_T = 16;
	const PAD_B = 22;

	const plotW = chartWidth - PAD_L - PAD_R;
	const plotH = H - PAD_T - PAD_B;
	const toY = (v: number) => PAD_T + ((1 - Math.max(-1, Math.min(1, v))) / 2) * plotH;

	const seriesByPair = useMemo(() => {
		const groups = new Map<string, RollingCorrelationResponse[]>();
		for (const pt of points) {
			const key = `${pt.strategy_a} × ${pt.strategy_b}`;
			const arr = groups.get(key) ?? [];
			arr.push(pt);
			groups.set(key, arr);
		}
		return [...groups.entries()].map(([pair, pts]) => ({
			pair,
			points: [...pts].sort((a, b) => a.trade_date.localeCompare(b.trade_date)),
		}));
	}, [points]);

	if (seriesByPair.length === 0) {
		return (
			<div
				data-testid="portfolio-rolling-corr-chart"
				className="flex h-36 items-center justify-center border-t border-(--border-subtle) text-xs text-(--text-secondary)"
			>
				暂无成对滚动相关性序列。
			</div>
		);
	}

	const palette = ["var(--brand-accent)", "var(--chart-run-2)", "var(--chart-run-3)", "var(--chart-run-4)"];
	const latestPt = seriesByPair[0]?.points.at(-1) ?? null;

	return (
		<div
			ref={containerRef}
			data-testid="portfolio-rolling-corr-chart"
			className="space-y-1.5 border-t border-(--border-subtle) pt-2 text-xs"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2">
				<span className="font-semibold text-(--text-primary)">滚动策略相关性曲线（成对 ρ）</span>
				{latestPt && (
					<span className="font-data tabular-nums text-(--text-secondary)">
						最新 {latestPt.trade_date}：ρ = {latestPt.correlation.toFixed(2)}
					</span>
				)}
			</div>
			<svg
				viewBox={`0 0 ${chartWidth} ${H}`}
				width="100%"
				height={H}
				className="block w-full"
				role="img"
				aria-label="策略组合滚动相关性曲线"
			>
				{[-1, 0, 0.5, 1].map((tick) => {
					const y = toY(tick);
					return (
						<g key={tick}>
							<line
								x1={PAD_L}
								x2={chartWidth - PAD_R}
								y1={y}
								y2={y}
								stroke={tick === 0 ? "var(--border-strong)" : "var(--border-subtle)"}
								strokeDasharray={tick === 0 ? undefined : "2 3"}
								strokeWidth={1}
							/>
							<text
								x={PAD_L - 6}
								y={y + 4}
								fontSize={12}
								textAnchor="end"
								className="fill-(--text-tertiary) font-data text-xs"
							>
								{tick.toFixed(1)}
							</text>
						</g>
					);
				})}
				{seriesByPair.map(({ pair, points: pairPts }, idx) => {
					const pathD = pairPts
						.map((pt, i) => {
							const x = PAD_L + (pairPts.length === 1 ? plotW / 2 : (i / (pairPts.length - 1)) * plotW);
							const y = toY(pt.correlation);
							return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
						})
						.join(" ");
					return <path key={pair} d={pathD} fill="none" stroke={palette[idx % palette.length]} strokeWidth={1.8} />;
				})}
			</svg>
		</div>
	);
}

export interface StrategyPortfolioAnalyticsSectionProps {
	readonly portfolio: StrategyPortfolioResponse;
	readonly effectiveAsOf: string | null;
	readonly lookbackDays: number;
	readonly rollingWindow: number;
	readonly onLookbackDaysChange: (value: number) => void;
	readonly onRollingWindowChange: (value: number) => void;
	readonly isLoading: boolean;
	readonly error: Error | null;
	readonly data: StrategyPortfolioAnalyticsResponse | undefined;
}

export function StrategyPortfolioAnalyticsSection({
	portfolio,
	effectiveAsOf,
	lookbackDays,
	rollingWindow,
	onLookbackDaysChange,
	onRollingWindowChange,
	isLoading,
	error,
	data,
}: StrategyPortfolioAnalyticsSectionProps) {
	return (
		<section
			aria-label="策略组合相关性与合成绩效分析"
			data-testid="portfolio-analytics-panel"
			className="space-y-3 border-t border-(--border-subtle) pt-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div>
					<h3 className="text-sm font-semibold text-(--text-primary)">组合分析 · {portfolio.name}</h3>
					<p className="text-(--text-secondary)">
						PIT 截止 {data?.as_of_date ?? (effectiveAsOf || "最新")} · {WEIGHTING_LABELS[portfolio.weighting_mode]}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					<label className="inline-flex items-center gap-1 text-(--text-secondary)">
						回看天数
						<input
							type="number"
							min={5}
							max={500}
							value={lookbackDays}
							onChange={(e) => onLookbackDaysChange(Math.max(5, Math.min(500, Number(e.currentTarget.value) || 60)))}
							className="h-7 w-16 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 font-data text-right tabular-nums"
						/>
					</label>
					<label className="inline-flex items-center gap-1 text-(--text-secondary)">
						滚动窗口
						<input
							type="number"
							min={2}
							max={120}
							value={rollingWindow}
							onChange={(e) => onRollingWindowChange(Math.max(2, Math.min(120, Number(e.currentTarget.value) || 20)))}
							className="h-7 w-16 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 font-data text-right tabular-nums"
						/>
					</label>
				</div>
			</div>

			{isLoading ? (
				<p className="text-(--text-secondary)">正在计算组合相关性矩阵与合成绩效…</p>
			) : error ? (
				<p role="alert" className="text-(--status-danger-fg)">
					组合分析加载失败：{describeApiError(error)}
				</p>
			) : data ? (
				<>
					<dl className="grid grid-cols-2 gap-3 border-y border-(--border-subtle) py-2.5 font-data tabular-nums sm:grid-cols-4 lg:grid-cols-7">
						{[
							["合成累计收益", formatSignedPct(data.total_return, 2)],
							["合成年化收益", formatSignedPct(data.annual_return, 2)],
							["年化波动率", formatPct(data.annual_volatility, 2)],
							["合成夏普", data.sharpe.toFixed(2)],
							["最大回撤", formatPct(data.max_drawdown, 2)],
							["卡玛比率", data.calmar.toFixed(2)],
							["分散化比率 DR", data.diversification_ratio.toFixed(2)],
						].map(([label, val]) => (
							<div key={label}>
								<dt className="font-sans text-xs text-(--text-tertiary)">{label}</dt>
								<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">{val}</dd>
							</div>
						))}
					</dl>

					<div className="flex flex-wrap items-center gap-3 text-xs">
						<span className="font-medium text-(--text-primary)">有效策略配权：</span>
						{Object.entries(data.member_weights).map(([sid, weight]) => (
							<span key={sid} className="font-data tabular-nums text-(--text-secondary)">
								{sid} <strong className="text-(--text-primary)">{(weight * 100).toFixed(1)}%</strong>
							</span>
						))}
					</div>

					<div className="grid gap-4 xl:grid-cols-2">
						<CorrelationMatrixGrid
							title="成员策略收益相关性矩阵"
							factorNames={data.strategy_ids}
							matrix={data.correlation_matrix}
							nDates={data.lookback_days}
							testId="portfolio-correlation-matrix"
						/>
						<RollingCorrelationChart points={data.rolling_correlations} />
					</div>
				</>
			) : null}
		</section>
	);
}
