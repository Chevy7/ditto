import { createFileRoute } from "@tanstack/react-router";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { BacktestDetailWorkflow } from "@/workflows/backtest-detail";

export const Route = createFileRoute("/research/backtests/$id")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestDetailRouteComponent,
});

function BacktestDetailRouteComponent() {
	const routeSearch = Route.useSearch();
	return <BacktestDetailWorkflow routeSearch={routeSearch} />;
}
