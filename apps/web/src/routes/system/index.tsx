import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { SystemPage } from "@/features/system";

type SystemTab = "overview" | "watermarks" | "dq" | "drift";

interface SystemRouteSearch {
	readonly tab?: SystemTab | undefined;
}

const VALID_TABS = new Set<string>(["overview", "watermarks", "dq", "drift"]);

export const Route = createFileRoute("/system/")({
	validateSearch: (search: Record<string, unknown>): SystemRouteSearch => {
		const rawTab = typeof search["tab"] === "string" ? search["tab"] : undefined;
		return {
			tab: rawTab && VALID_TABS.has(rawTab) ? (rawTab as SystemTab) : undefined,
		};
	},
	component: SystemRouteComponent,
});

function SystemRouteComponent() {
	const search = Route.useSearch();
	const navigate = useNavigate();

	return (
		<SystemPage
			activeTab={search.tab ?? "overview"}
			onTabChange={(tab) => {
				void navigate({
					to: "/system",
					search: { tab: tab === "overview" ? undefined : tab },
					replace: true,
				});
			}}
		/>
	);
}
