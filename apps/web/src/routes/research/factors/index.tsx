import { createFileRoute } from "@tanstack/react-router";
import { useCallback, useState } from "react";
import { FactorLabPage, FactorQuickChartRiskPanel, type FactorQuickChartSelection } from "@/features/research";
import { parseFactorLabRouteSearch } from "@/lib/recent-research";
import { type LinkedQuickChartTarget, LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export const Route = createFileRoute("/research/factors/")({
	validateSearch: parseFactorLabRouteSearch,
	component: FactorLabRouteComponent,
});

function FactorLabRouteComponent() {
	const { factor, preset, tab, month, studyId, resume } = Route.useSearch();
	const [quickTarget, setQuickTarget] = useState<LinkedQuickChartTarget | null>(null);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);

	const handleOpenQuickChart = useCallback((selection: FactorQuickChartSelection) => {
		setReturnFocusEl(document.activeElement instanceof HTMLElement ? document.activeElement : null);
		setQuickTarget({
			instrumentId: selection.instrumentId,
			ticker: selection.tsCode,
			name: selection.name,
			observeDate: selection.latestDate,
			extraPanels: <FactorQuickChartRiskPanel selection={selection} />,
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
				{...(factor !== undefined ? { initialFactor: factor } : {})}
				{...(preset !== undefined ? { initialPreset: preset } : {})}
				{...(tab !== undefined ? { initialTab: tab } : {})}
				{...(month !== undefined ? { initialMonth: month } : {})}
				{...(studyId !== undefined ? { initialStudyId: studyId } : {})}
				{...(resume === "1" ? { resumeFromRecent: true } : {})}
				onOpenQuickChart={handleOpenQuickChart}
			/>
		</LinkedQuickChartWorkflow>
	);
}
