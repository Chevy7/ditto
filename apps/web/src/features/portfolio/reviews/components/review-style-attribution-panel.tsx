import { ContributionBar } from "@/components/data";
import type { StyleAttributionResponse } from "../../api/review-cockpit";

const STYLE_LABELS: Readonly<Record<string, string>> = {
	Size: "市值 Size",
	Beta: "贝塔 Beta",
	Momentum: "动量 Momentum",
	Volatility: "残差波动 Volatility",
	Value: "估值 Value",
	Liquidity: "流动性 Liquidity",
};

function fmtSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

function fmtSignedBps(val: number): string {
	const bps = val * 10_000;
	const sign = bps > 0 ? "+" : bps < 0 ? "−" : "";
	return `${sign}${Math.abs(bps).toFixed(1)} bps`;
}

function fmtSignedExposure(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${Math.abs(val).toFixed(2)}σ`;
}

function pnlToneClass(val: number): string {
	if (val > 0) return "text-(--market-up-fg)";
	if (val < 0) return "text-(--market-down-fg)";
	return "text-(--color-foreground-secondary)";
}

export interface ReviewStyleAttributionPanelProps {
	readonly styleAttribution: StyleAttributionResponse;
}

/**
 * Lazy-loaded CNE6-Lite 6-Style Attribution Carino decomposition panel:
 * Industry contribution + 6 Style contributions (Size, Beta, Momentum, Volatility, Value, Liquidity)
 * + Specific stock-selection residual.
 */
export function ReviewStyleAttributionPanel({ styleAttribution }: ReviewStyleAttributionPanelProps) {
	const maxAbsContrib = Math.max(
		0.0001,
		Math.abs(styleAttribution.industry_contribution),
		Math.abs(styleAttribution.specific_contribution),
		...styleAttribution.styles.map((item) => Math.abs(item.contribution)),
	);

	return (
		<section
			aria-label="CNE6-Lite 六大风格与特质选股收益归因"
			data-testid="review-style-attribution-panel"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-3 text-xs"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h2 className="text-sm font-semibold text-(--color-foreground)">
						CNE6-Lite 多风格归因（行业 + 6 风格 + 特质选股 Carino 链接）
					</h2>
					<p className="mt-0.5 text-(--color-foreground-secondary)">
						剥离市值、贝塔、动量、残差波动、估值与流动性系统性风格敞口，量化纯特质选股 Alpha 贡献。
					</p>
				</div>
				<span className="font-data tabular-nums text-(--color-foreground-secondary)">
					核算 {styleAttribution.periods_count} 日 · 链接误差 {fmtSignedBps(styleAttribution.residual_error)}
				</span>
			</div>

			{/* Top-level Carino 3-pillar closure strip */}
			<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 font-data tabular-nums">
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">区间总超额收益</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(styleAttribution.excess_return)}`}>
						{fmtSignedPct(styleAttribution.excess_return)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						组合 {fmtSignedPct(styleAttribution.portfolio_return)} vs 基准{" "}
						{fmtSignedPct(styleAttribution.benchmark_return)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">申万行业贡献</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(styleAttribution.industry_contribution)}`}>
						{fmtSignedPct(styleAttribution.industry_contribution)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(styleAttribution.industry_contribution)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">六大风格合计贡献</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(styleAttribution.style_total_contribution)}`}>
						{fmtSignedPct(styleAttribution.style_total_contribution)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(styleAttribution.style_total_contribution)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--brand-accent)/40 bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">特质选股残差 Alpha</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(styleAttribution.specific_contribution)}`}>
						{fmtSignedPct(styleAttribution.specific_contribution)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(styleAttribution.specific_contribution)}
					</div>
				</div>
			</div>

			{/* 6-Style Breakdown Rows */}
			<div className="overflow-x-auto rounded-(--radius-sm) border border-(--color-border-subtle)">
				<table aria-label="六大风格收益归因明细" className="w-full border-collapse text-xs">
					<thead>
						<tr className="border-b border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)">
							<th scope="col" className="px-3 py-1.5 text-left font-medium">
								风格因子
							</th>
							<th scope="col" className="px-3 py-1.5 text-right font-medium">
								平均主动暴露
							</th>
							<th scope="col" className="px-3 py-1.5 text-left font-medium">
								贡献方向与幅度
							</th>
							<th scope="col" className="px-3 py-1.5 text-right font-medium">
								收益贡献 (%)
							</th>
							<th scope="col" className="px-3 py-1.5 text-right font-medium">
								贡献 (bps)
							</th>
						</tr>
					</thead>
					<tbody className="divide-y divide-(--color-border-subtle)">
						{styleAttribution.styles.map((item) => (
							<tr key={item.style}>
								<td className="px-3 py-1.5 font-medium text-(--color-foreground)">
									{STYLE_LABELS[item.style] ?? item.style}
								</td>
								<td className="px-3 py-1.5 text-right font-data tabular-nums text-(--color-foreground-secondary)">
									{fmtSignedExposure(item.avg_active_exposure)}
								</td>
								<td className="w-40 px-3 py-1.5">
									<ContributionBar
										value={item.contribution}
										maxAbsValue={maxAbsContrib}
										label={`${item.style} 风格贡献 ${fmtSignedPct(item.contribution)}`}
									/>
								</td>
								<td
									className={`px-3 py-1.5 text-right font-data font-medium tabular-nums ${pnlToneClass(item.contribution)}`}
								>
									{fmtSignedPct(item.contribution)}
								</td>
								<td className="px-3 py-1.5 text-right font-data tabular-nums text-(--color-foreground-secondary)">
									{fmtSignedBps(item.contribution)}
								</td>
							</tr>
						))}
						<tr className="bg-(--color-surface-strip)/60 font-medium">
							<td className="px-3 py-1.5 text-(--color-foreground)">特质选股残差（剥离行业+风格后）</td>
							<td className="px-3 py-1.5 text-right font-data text-(--color-foreground-secondary)">—</td>
							<td className="w-40 px-3 py-1.5">
								<ContributionBar
									value={styleAttribution.specific_contribution}
									maxAbsValue={maxAbsContrib}
									label={`特质选股残差 ${fmtSignedPct(styleAttribution.specific_contribution)}`}
								/>
							</td>
							<td
								className={`px-3 py-1.5 text-right font-data tabular-nums ${pnlToneClass(styleAttribution.specific_contribution)}`}
							>
								{fmtSignedPct(styleAttribution.specific_contribution)}
							</td>
							<td className="px-3 py-1.5 text-right font-data tabular-nums text-(--color-foreground-secondary)">
								{fmtSignedBps(styleAttribution.specific_contribution)}
							</td>
						</tr>
					</tbody>
				</table>
			</div>
		</section>
	);
}
