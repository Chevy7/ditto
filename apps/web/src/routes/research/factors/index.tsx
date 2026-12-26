import { createFileRoute } from "@tanstack/react-router";
import { FactorLabPage, FactorQuickChartRiskPanel } from "@/features/research";
import { parseFactorLabRouteSearch } from "@/lib/recent-research";
import { LinkedQuickChartWorkflow, useLinkedQuickChartState } from "@/workflows/quick-chart";

export const Route = createFileRoute("/research/factors/")({
	validateSearch: parseFactorLabRouteSearch,
	component: FactorLabRouteComponent,
});

function FactorLabRouteComponent() {
	const { factor, preset, tab, month, studyId, resume } = Route.useSearch();
	const quickChart = useLinkedQuickChartState();
	return (
		<LinkedQuickChartWorkflow
			open={quickChart.open}
			target={quickChart.target}
			onClose={quickChart.close}
			returnFocusEl={quickChart.returnFocusEl}
		>
			<FactorLabPage
				key={studyId ? JSON.stringify([studyId, month]) : ""}
				{...(factor !== undefined ? { initialFactor: factor } : {})}
				{...(preset !== undefined ? { initialPreset: preset } : {})}
				{...(tab !== undefined ? { initialTab: tab } : {})}
				{...(month !== undefined ? { initialMonth: month } : {})}
				{...(studyId !== undefined ? { initialStudyId: studyId } : {})}
				{...(resume === "1" ? { resumeFromRecent: true } : {})}
				onOpenQuickChart={(selection) =>
					quickChart.openTarget({
						instrumentId: selection.instrumentId,
						ticker: selection.tsCode,
						name: selection.name,
						observeDate: selection.latestDate,
						extraPanels: <FactorQuickChartRiskPanel selection={selection} />,
					})
				}
			/>
		</LinkedQuickChartWorkflow>
	);
}
