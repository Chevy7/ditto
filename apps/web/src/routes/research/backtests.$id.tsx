import { createFileRoute } from "@tanstack/react-router";
import { BacktestPage, buildBacktestTradeQuickChartTarget } from "@/features/backtests";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { LinkedQuickChartWorkflow, useLinkedQuickChartState } from "@/workflows/quick-chart";

export const Route = createFileRoute("/research/backtests/$id")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestDetailRouteComponent,
});

function BacktestDetailRouteComponent() {
	const routeSearch = Route.useSearch();
	const navigate = Route.useNavigate();
	const quickChart = useLinkedQuickChartState();
	return (
		<LinkedQuickChartWorkflow
			open={quickChart.open}
			target={quickChart.target}
			onClose={quickChart.close}
			returnFocusEl={quickChart.returnFocusEl}
		>
			<BacktestPage
				routeSearch={routeSearch}
				onTabChange={(tab) => {
					void navigate({ replace: true, resetScroll: false, search: { ...routeSearch, tab } });
				}}
				onOpenTradeQuickChart={(trade) => quickChart.openTarget(buildBacktestTradeQuickChartTarget(trade))}
			/>
		</LinkedQuickChartWorkflow>
	);
}
