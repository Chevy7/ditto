import { createFileRoute } from "@tanstack/react-router";
import { PortfolioSignalsWorkflow } from "@/workflows/portfolio-signals";

export const Route = createFileRoute("/portfolio/signals")({
	component: PortfolioSignalsWorkflow,
	staticData: { title: "今日信号" },
});
