import { createFileRoute } from "@tanstack/react-router";
import { PortfolioSignalsWorkflow } from "@/workflows/portfolio-signals";

export interface SignalsRouteSearch {
	readonly mode?: "browse" | "verify" | "batch";
}

function parseMode(val: unknown): "browse" | "verify" | "batch" | undefined {
	return val === "browse" || val === "verify" || val === "batch" ? val : undefined;
}

export const Route = createFileRoute("/portfolio/signals")({
	validateSearch: (search: Record<string, unknown>): SignalsRouteSearch => {
		const mode = parseMode(search["mode"]);
		return mode ? { mode } : {};
	},
	component: SignalsRouteComponent,
});

function SignalsRouteComponent() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<PortfolioSignalsWorkflow
			initialViewMode={search.mode ?? "verify"}
			onViewModeChange={(mode) => {
				void navigate({
					search: (prev: SignalsRouteSearch) => ({ ...prev, mode }),
					replace: true,
				});
			}}
		/>
	);
}
