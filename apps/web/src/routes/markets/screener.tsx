import { createFileRoute } from "@tanstack/react-router";
import type { ScreenerChangeFilter, ScreenerViewTab } from "@/features/screener";
import { ScreenerWorkflow } from "@/workflows/screener";

export interface ScreenerRouteSearch {
	readonly filter?: ScreenerChangeFilter | undefined;
	readonly tab?: ScreenerViewTab | undefined;
}

function parseFilter(raw: unknown): ScreenerChangeFilter | undefined {
	return raw === "all" || raw === "added" || raw === "exited" ? raw : undefined;
}

function parseTab(raw: unknown): ScreenerViewTab | undefined {
	return raw === "changes" || raw === "run" ? raw : undefined;
}

export const Route = createFileRoute("/markets/screener")({
	validateSearch: (search: Record<string, unknown>): ScreenerRouteSearch => ({
		filter: parseFilter(search["filter"]),
		tab: parseTab(search["tab"]),
	}),
	component: ScreenerRouteComponent,
});

function ScreenerRouteComponent() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<ScreenerWorkflow
			initialFilter={search.filter ?? "all"}
			onFilterChange={(filter) => {
				void navigate({ search: (prev: ScreenerRouteSearch) => ({ ...prev, filter }), replace: true });
			}}
			initialTab={search.tab ?? "changes"}
			onTabChange={(tab) => {
				void navigate({ search: (prev: ScreenerRouteSearch) => ({ ...prev, tab }), replace: true });
			}}
		/>
	);
}
