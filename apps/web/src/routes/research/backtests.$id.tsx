import { createFileRoute } from "@tanstack/react-router";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { BacktestDetailWorkflow } from "@/workflows/backtest-detail";

export const Route = createFileRoute("/research/backtests/$id")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestDetailRouteComponent,
	staticData: { title: "回测结果" },
});

function BacktestDetailRouteComponent() {
	const routeSearch = Route.useSearch();
	return <BacktestDetailWorkflow routeSearch={routeSearch} />;
}
