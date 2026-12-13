import { createFileRoute } from "@tanstack/react-router";
import { ScreenerWorkflow } from "@/workflows/screener";

export const Route = createFileRoute("/markets/screener")({
	component: ScreenerWorkflow,
	staticData: { title: "选股器 v2" },
});
