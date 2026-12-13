import { createFileRoute } from "@tanstack/react-router";
import { StrategyListV3Page } from "@/features/strategy";

export const Route = createFileRoute("/research/strategies/")({
	component: StrategyListV3Page,
	staticData: { title: "策略库" },
});
