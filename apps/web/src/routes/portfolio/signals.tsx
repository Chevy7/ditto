import { createFileRoute } from "@tanstack/react-router";
import { SignalsPage, type SignalsViewMode } from "@/features/portfolio";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export interface SignalsRouteSearch {
	readonly mode?: SignalsViewMode;
}

function parseMode(val: unknown): SignalsViewMode | undefined {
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
		<SignalsPage
			initialViewMode={search.mode ?? "verify"}
			onViewModeChange={(mode) => {
				void navigate({
					search: (prev: SignalsRouteSearch) => ({ ...prev, mode }),
					replace: true,
				});
			}}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
