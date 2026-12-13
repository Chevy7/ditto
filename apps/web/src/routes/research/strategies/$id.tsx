import { createFileRoute } from "@tanstack/react-router";
import { StrategyStudioV3Page } from "@/features/strategy";

export const Route = createFileRoute("/research/strategies/$id")({
	component: StrategyStudioRoute,
	staticData: { title: "5 积木 Strategy Studio" },
});

function StrategyStudioRoute() {
	const { id } = Route.useParams();
	return <StrategyStudioV3Page key={id} strategyId={id} />;
}
