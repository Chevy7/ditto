import { createFileRoute } from "@tanstack/react-router";
import { useCallback, useState } from "react";
import { BacktestPage, type BacktestTradeRecord, buildBacktestTradeQuickChartTarget } from "@/features/backtest";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { type LinkedQuickChartTarget, LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export const Route = createFileRoute("/research/backtests/$id")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestDetailRouteComponent,
});

function BacktestDetailRouteComponent() {
	const routeSearch = Route.useSearch();
	const [quickTarget, setQuickTarget] = useState<LinkedQuickChartTarget | null>(null);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);

	const handleOpenTradeQuickChart = useCallback((trade: BacktestTradeRecord) => {
		setReturnFocusEl(document.activeElement instanceof HTMLElement ? document.activeElement : null);
		setQuickTarget(buildBacktestTradeQuickChartTarget(trade));
	}, []);

	return (
		<LinkedQuickChartWorkflow
			open={quickTarget !== null}
			target={quickTarget}
			onClose={() => setQuickTarget(null)}
			returnFocusEl={returnFocusEl}
		>
			<BacktestPage routeSearch={routeSearch} onOpenTradeQuickChart={handleOpenTradeQuickChart} />
		</LinkedQuickChartWorkflow>
	);
}
