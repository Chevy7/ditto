import { createFileRoute } from "@tanstack/react-router";
import { StrategyStudioWorkflow } from "@/workflows/strategy-studio";

export const Route = createFileRoute("/research/strategies/$id")({
	component: StrategyStudioRoute,
	staticData: { title: "5 积木 Strategy Studio" },
});

function StrategyStudioRoute() {
	const { id } = Route.useParams();
	return <StrategyStudioWorkflow strategyId={id} />;
}
