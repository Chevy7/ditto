import { useId, useMemo } from "react";

const BENCHMARK_FALLBACK_LABEL: Record<string, string> = {
	no_pit_visible_index_weights: "该时段没有当时可见的指数成分权重",
	no_active_portfolio_periods: "这些时段没有持仓",
};

/** The backend reason is ``<code>(<fallen>/<total> periods)``; known codes read in Chinese. */
export function benchmarkFallbackLabel(reason: string): string {
	const match = /^([a-z_]+)(?:\((\d+)\/(\d+) periods\))?$/u.exec(reason);
	if (!match?.[1]) return reason;
	const label = BENCHMARK_FALLBACK_LABEL[match[1]] ?? match[1];
	return match[2] && match[3] ? `${label}（${match[2]}/${match[3]} 个时段）` : label;
}

export interface BrinsonBucketItem {
	readonly bucket: string;
	readonly avgPortfolioWeight: number;
	readonly avgBenchmarkWeight: number;
	readonly portfolioReturn: number;
	readonly benchmarkReturn: number;
	readonly allocationEffect: number;
	readonly selectionEffect: number;
	readonly interactionEffect: number;
	readonly totalEffect: number;
}

export interface BrinsonAttributionChartProps {
	readonly portfolioReturn: number;
	readonly benchmarkReturn: number;
	readonly excessReturn: number;
	readonly totalAllocation: number;
	readonly totalSelection: number;
	readonly totalInteraction: number;
	readonly residualError: number;
	readonly benchmarkIndexCode?: string | undefined;
	readonly benchmarkCaliber?: "index_weights" | "equal_weight_fallback" | undefined;
	readonly benchmarkFallbackReason?: string | null | undefined;
	readonly buckets: readonly BrinsonBucketItem[];
	readonly testId?: string | undefined;
}

function formatSignedPct(fraction: number): string {
	const pct = fraction * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(2)}%`;
}

function formatWeightPct(fraction: number): string {
	return `${(fraction * 100).toFixed(1)}%`;
}

const SVG_WIDTH = 220;
const SVG_HEIGHT = 20;
const MID_X = SVG_WIDTH / 2;
const HALF_BAR_MAX = SVG_WIDTH / 2 - 8;

/**
 * Brinson-Fachler attribution horizontal bar chart with strict identity verification.
 * Pure SVG + semantic Graphite G tokens; no inline styles.
 */
export function BrinsonAttributionChart({
	portfolioReturn,
	benchmarkReturn,
	excessReturn,
	totalAllocation,
	totalSelection,
	totalInteraction,
	residualError,
	benchmarkIndexCode,
	benchmarkCaliber,
	benchmarkFallbackReason,
	buckets,
	testId = "brinson-attribution-chart",
}: BrinsonAttributionChartProps) {
	const headingId = useId();
	const maxAbs = useMemo(() => {
		let peak = 0.001;
		for (const item of buckets) {
			peak = Math.max(
				peak,
				Math.abs(item.allocationEffect),
				Math.abs(item.selectionEffect),
				Math.abs(item.interactionEffect),
				Math.abs(item.totalEffect),
			);
		}
		return peak;
	}, [buckets]);

	const identityOk = Math.abs(residualError) <= 1e-6;

	return (
		<section
			aria-labelledby={headingId}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<h3 id={headingId} className="text-sm font-semibold text-(--color-foreground)">
							Brinson–Fachler 行业归因（申万一级 + Cash/Unclassified）
						</h3>
						{benchmarkCaliber && (
							<span
								data-testid="brinson-benchmark-caliber"
								className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs ${
									benchmarkCaliber === "equal_weight_fallback"
										? "border-(--risk-medium-fg)/50 bg-(--risk-medium-bg) text-(--risk-medium-fg)"
										: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)"
								}`}
							>
								{benchmarkCaliber === "equal_weight_fallback"
									? `行业等权降级（非真实宽基权重）${benchmarkIndexCode ? ` · 目标 ${benchmarkIndexCode}` : ""}`
									: `真实指数权重 · ${benchmarkIndexCode ?? "宽基"}（Carino 多期）`}
							</span>
						)}
					</div>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						组合 {formatSignedPct(portfolioReturn)} vs 基准 {formatSignedPct(benchmarkReturn)} · 超额{" "}
						<span className="font-data tabular-nums text-(--color-foreground)">{formatSignedPct(excessReturn)}</span>
						{benchmarkCaliber === "equal_weight_fallback" && benchmarkFallbackReason
							? ` · 降级原因：${benchmarkFallbackLabel(benchmarkFallbackReason)}`
							: ""}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-3 font-data text-xs tabular-nums">
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-xs bg-(--chart-run-1)" aria-hidden="true" />
						配置 A {formatSignedPct(totalAllocation)}
					</span>
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-xs bg-(--chart-run-2)" aria-hidden="true" />
						选股 S {formatSignedPct(totalSelection)}
					</span>
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-xs bg-(--chart-run-6)" aria-hidden="true" />
						交互 I {formatSignedPct(totalInteraction)}
					</span>
					<span
						data-testid={`${testId}-identity`}
						className={`rounded-(--radius-sm) border px-1.5 py-0.5 ${
							identityOk
								? "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)"
								: "border-(--risk-critical-fg) bg-(--risk-critical-bg) text-(--risk-critical-fg)"
						}`}
					>
						{identityOk ? "Σ(A+S+I) = 超额" : `残差 ${formatSignedPct(residualError)}`}
					</span>
				</div>
			</div>

			{buckets.length === 0 ? (
				<p className="py-6 text-center text-xs text-(--color-foreground-secondary)">当前期间暂无可归因持仓桶。</p>
			) : (
				<div className="mt-2 overflow-x-auto">
					<div className="min-w-[660px] divide-y divide-(--color-border-subtle)">
						<div className="grid grid-cols-[minmax(108px,1.2fr)_72px_minmax(156px,1.4fr)_74px_74px_74px_78px] items-center gap-2 pb-1.5 text-xs text-(--color-foreground-secondary)">
							<span>行业 / 桶</span>
							<span className="text-right">权重(P/B)</span>
							<span className="text-center">A / S / I 归因条</span>
							<span className="text-right">配置 A</span>
							<span className="text-right">选股 S</span>
							<span className="text-right">交互 I</span>
							<span className="text-right">合计</span>
						</div>
						{buckets.map((item) => {
							const allocW = (Math.abs(item.allocationEffect) / maxAbs) * HALF_BAR_MAX;
							const allocX = item.allocationEffect >= 0 ? MID_X : MID_X - allocW;
							const selW = (Math.abs(item.selectionEffect) / maxAbs) * HALF_BAR_MAX;
							const selX = item.selectionEffect >= 0 ? MID_X : MID_X - selW;
							const interW = (Math.abs(item.interactionEffect) / maxAbs) * HALF_BAR_MAX;
							const interX = item.interactionEffect >= 0 ? MID_X : MID_X - interW;

							return (
								<div
									key={item.bucket}
									data-testid={`${testId}-row-${item.bucket}`}
									className="grid grid-cols-[minmax(108px,1.2fr)_72px_minmax(156px,1.4fr)_74px_74px_74px_78px] items-center gap-2 py-1.5 text-xs hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									<span className="truncate font-medium text-(--color-foreground)" title={item.bucket}>
										{item.bucket}
									</span>
									<span className="text-right font-data tabular-nums text-(--color-foreground-secondary)">
										{formatWeightPct(item.avgPortfolioWeight)}/{formatWeightPct(item.avgBenchmarkWeight)}
									</span>
									<svg
										viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
										className="h-5 w-full"
										role="img"
										aria-label={`${item.bucket} 配置 ${formatSignedPct(item.allocationEffect)} 选股 ${formatSignedPct(item.selectionEffect)} 交互 ${formatSignedPct(item.interactionEffect)}`}
									>
										<line
											x1={MID_X}
											x2={MID_X}
											y1={1}
											y2={SVG_HEIGHT - 1}
											stroke="var(--chart-zero-line)"
											strokeWidth={1}
										/>
										<rect x={allocX} y={2} width={Math.max(allocW, 1)} height={4} rx={1} fill="var(--chart-run-1)" />
										<rect x={selX} y={8} width={Math.max(selW, 1)} height={4} rx={1} fill="var(--chart-run-2)" />
										<rect x={interX} y={14} width={Math.max(interW, 1)} height={4} rx={1} fill="var(--chart-run-6)" />
									</svg>
									<span className="text-right font-data tabular-nums text-(--color-foreground-secondary)">
										{formatSignedPct(item.allocationEffect)}
									</span>
									<span className="text-right font-data tabular-nums text-(--color-foreground-secondary)">
										{formatSignedPct(item.selectionEffect)}
									</span>
									<span className="text-right font-data tabular-nums text-(--color-foreground-secondary)">
										{formatSignedPct(item.interactionEffect)}
									</span>
									<span
										className={`text-right font-data font-medium tabular-nums ${
											item.totalEffect > 0
												? "text-(--market-up-fg)"
												: item.totalEffect < 0
													? "text-(--market-down-fg)"
													: "text-(--color-foreground-secondary)"
										}`}
									>
										{formatSignedPct(item.totalEffect)}
									</span>
								</div>
							);
						})}
					</div>
				</div>
			)}
		</section>
	);
}
