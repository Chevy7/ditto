import { useCallback, useState } from "react";
import { FactorLabPage, type FactorLabPageProps, type FactorQuickChartSelection } from "@/features/research";
import { type LinkedQuickChartTarget, LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export interface FactorLabWorkflowProps {
	readonly initialFactor?: FactorLabPageProps["initialFactor"];
	readonly initialPreset?: FactorLabPageProps["initialPreset"];
	readonly initialTab?: FactorLabPageProps["initialTab"];
	readonly resumeFromRecent?: FactorLabPageProps["resumeFromRecent"];
}

export function FactorLabWorkflow({
	initialFactor,
	initialPreset,
	initialTab,
	resumeFromRecent,
}: FactorLabWorkflowProps) {
	const [quickTarget, setQuickTarget] = useState<LinkedQuickChartTarget | null>(null);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);

	const handleOpenQuickChart = useCallback((selection: FactorQuickChartSelection) => {
		setReturnFocusEl(document.activeElement instanceof HTMLElement ? document.activeElement : null);
		setQuickTarget({
			instrumentId: selection.instrumentId,
			ticker: selection.tsCode,
			name: selection.name,
			observeDate: selection.latestDate,
			extraPanels: (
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
			),
		});
	}, []);

	return (
		<LinkedQuickChartWorkflow
			open={quickTarget !== null}
			target={quickTarget}
			onClose={() => setQuickTarget(null)}
			returnFocusEl={returnFocusEl}
		>
			<FactorLabPage
				{...(initialFactor !== undefined ? { initialFactor } : {})}
				{...(initialPreset !== undefined ? { initialPreset } : {})}
				{...(initialTab !== undefined ? { initialTab } : {})}
				{...(resumeFromRecent !== undefined ? { resumeFromRecent } : {})}
				onOpenQuickChart={handleOpenQuickChart}
			/>
		</LinkedQuickChartWorkflow>
	);
}
