import { createFileRoute } from "@tanstack/react-router";
import { StrategyListPage } from "@/features/strategies";

export const Route = createFileRoute("/research/strategies/")({
	component: StrategyListPage,
});
