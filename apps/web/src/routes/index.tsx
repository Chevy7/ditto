import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { HomePage } from "@/workflows/home-dashboard";

export interface TodayRouteSearch {
	readonly sort?: "risk" | "pnl" | undefined;
}

export const Route = createFileRoute("/")({
	validateSearch: (search: Record<string, unknown>): TodayRouteSearch => ({
		sort: search["sort"] === "pnl" ? "pnl" : search["sort"] === "risk" ? "risk" : undefined,
	}),
	component: TodayRouteComponent,
});

function TodayRouteComponent() {
	const search = Route.useSearch();
	const navigate = useNavigate();
	return (
		<HomePage
			initialSortMode={search.sort ?? "risk"}
			onSortModeChange={(nextSort) => {
				void navigate({ to: "/", search: { sort: nextSort }, replace: true });
			}}
		/>
	);
}
