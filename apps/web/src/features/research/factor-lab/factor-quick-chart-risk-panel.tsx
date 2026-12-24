import type { FactorQuickChartSelection } from "./factor-quadrant-diagnostics";

export function FactorQuickChartRiskPanel({ selection }: { readonly selection: FactorQuickChartSelection }) {
	return (
		<div
			data-testid="factor-quick-chart-risk-panel"
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5 text-xs"
		>
			<div className="mb-1 font-semibold text-(--color-foreground)">截面因子与排雷胶囊</div>
			<div className="flex flex-wrap items-center gap-2 font-data text-(--color-foreground-secondary) tabular-nums">
				<span className="rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 py-0.5 text-(--color-foreground)">
					得分 {selection.factorValue >= 0 ? "+" : "−"}
					{Math.abs(selection.factorValue).toFixed(3)}
				</span>
				<span className="rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 py-0.5">
					行业 {selection.industry || "未分类"}
				</span>
				<span className="rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 py-0.5">
					流通市值 {selection.circMv !== null ? `${(selection.circMv / 1e8).toFixed(1)} 亿` : "—"}
				</span>
				<span className="rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 py-0.5">
					已通过当前可交易池掩码校验
				</span>
			</div>
		</div>
	);
}
