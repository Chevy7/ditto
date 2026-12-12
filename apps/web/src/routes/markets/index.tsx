import { createFileRoute } from "@tanstack/react-router";
import type { MarketsViewMode } from "@/features/markets";
import { MarketsPage } from "@/workflows/market-pages";

interface MarketsSearch {
	readonly view?: MarketsViewMode | undefined;
}

function parseMarketsSearch(search: Record<string, unknown>): MarketsSearch {
	const raw = search["view"];
	if (raw === "macro" || raw === "industry" || raw === "etf") return { view: raw };
	return {};
}

function MarketsIndexRoute() {
	const { view } = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<MarketsPage
			view={view ?? "macro"}
			onViewChange={(next) => {
				void navigate({ search: { view: next } });
			}}
		/>
	);
}

export const Route = createFileRoute("/markets/")({
	validateSearch: parseMarketsSearch,
	component: MarketsIndexRoute,
	staticData: { title: "市场总览" },
});
